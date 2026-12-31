# Investigation: a Samsung TV's one-hour application-clock error

## Configuration and date

- Test date: December 30–31, 2026, local time.
- Region: British Columbia, Canada, with permanent Pacific time (UTC−07:00).
- TV: Samsung UN55NU6950, software T-KTSUAKUC-1350.7; browser user agent reported Tizen 4.0 / Chromium 56.
- Router: ASUS RT-AX86U Pro, ASUSWRT VPN Fusion.
- Docker host: Synology DS1522+, Container Manager, macvlan network.
- VPN egress: Phoenix, Arizona, via Private Internet Access.
- TV app: Plex, with the built-in browser used as an independent check.

IP addresses, MAC addresses, serials, private usernames, credentials and account/device IDs have been omitted. This is one device's troubleshooting record, not a claim that every Samsung model operates identically.

## What was observed

The native clock could be adjusted to local time, but the TV browser reported `America/Vancouver` with Pacific Standard Time (UTC−08:00); Plex matched the browser rather than the native adjustment. Reinstallation, manual time changes and routine reboots were not reliable solutions.

The TV queried:

```http
GET /openapi/timesync?client=TimeAgent/1.0 HTTP/1.1
Host: time.samsungcloudsolution.com
Accept: */*
```

The cleartext endpoint returned HTTP 200 and a 16-byte binary body. Example sanitized response bodies from the original tests (only timestamp bytes):

| Egress | Body, hex (16 bytes) |
| --- | --- |
| B.C. | `f95842cba2010000f95842cba2010000` |
| Phoenix | `165b42cba2010000165b42cba2010000` |

Both bodies decode as two identical little-endian unsigned 64-bit values, consistent with Unix epoch milliseconds. The difference between requests is 541 milliseconds, not a one-hour change. No distinct offset or location field was found in these observed bodies. This does not exclude other behavior on that endpoint for other requests.

An exploratory direct request to `/openapi/zipcode/timezoneoffset` with no parameters returned HTTP 203 and an empty body. The TV was not observed calling that path. Its role and any expected parameters are unknown.

## The important distinction

Several experiments showed that the TV could retain its previous runtime zone until a cold boot or later synchronization. A correct clock during a single trial was therefore not sufficient to demonstrate that the new configuration worked.

| Configuration | Observed outcome |
| --- | --- |
| Normal Canadian egress, stock DNS | Wrong app/runtime offset |
| Entire TV via Phoenix VPN, stock DNS | MST / correct offset |
| TV through normal egress; time hostname via HTTP-only relay in Phoenix | Did not reliably establish MST from PST |
| TV through normal egress; both HTTP and HTTPS via Phoenix relay | Correct MST-equivalent app time after cold reboot; other TV features worked in checks |

During the HTTP-only trial a targeted local packet capture revealed the missing traffic. The following excerpt is **schematic**, condensed from the capture and with LAN addresses removed:

```text
t+0.000 s  TV -> relay:443    SYN
t+0.000 s  TV -> relay:80     SYN
t+0.000 s  relay:443 -> TV    RST
t+0.000 s  relay:80 -> TV     SYN-ACK
t+0.088 s  TV -> relay:80     GET /openapi/timesync?client=TimeAgent/1.0
t+0.455 s  relay:80 -> TV     HTTP 200 + 16-byte response
t+43.698 s TV -> relay:443    SYN
t+43.698 s relay:443 -> TV    RST
```

An upstream TLS 1.2 handshake was also observed during diagnostics. The TV subsequently worked when transparent TCP passthrough was enabled on port 443, routing the encrypted traffic via the same Phoenix egress as port 80.

## Conclusions and limits

**Confirmed:** the local DNS override and selective routing can send connections to this specific Samsung hostname through a different public egress without routing all the TV's app and media traffic through a VPN. HTTP and HTTPS connections to that hostname were both observed. The final reference configuration worked on the tested TV following a cold reboot.

**Strongly suggested:** the HTTPS connection was important to obtaining the desired runtime time zone; the missing 443 forwarding accounts for the earlier misleading results.

**Not established:** the particular HTTPS path or payload, precisely how the device chooses its region or offset, whether the classification takes place on Samsung's server or the client, which newer models are affected, or whether alternative endpoints exist. The final configuration was not subjected to extensive overnight/reboot/VPN-disconnection testing.

The original working service used a small HTTP reverse proxy on port 80 and raw TCP relay on port 443, with dnsmasq and router policy routing. This repository refactors both data paths into one raw TCP relay, preserving what the TV sends and receives rather than parsing HTTP. It also adds configurable IPs, supervision and an offline test suite. The refactored release has not been verified on the original hardware yet.

## Why document this?

The most useful finding was not the choice of VPN provider. It was learning that the existing time hostname is contacted over **both transports**, that the HTTP timestamp by itself does not explain the regional behavior, and that only the time-service traffic needs selective routing on the tested configuration.

If a vendor update fixes the TV's time-zone handling, remove the relay and return the TV's DNS to automatic.
