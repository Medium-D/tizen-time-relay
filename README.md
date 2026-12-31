# Tizen Time Relay

A narrow network workaround for Samsung Smart TVs that display the correct time in the TV settings but the wrong local time in apps such as Plex.

The relay sends **only connections to Samsung's time-service hostname** through a selected VPN egress. The TV itself, local Plex traffic, streaming services and other devices keep their normal connection.

> **Experimental, unofficial workaround.** The original HTTP + HTTPS relay was verified on one Samsung TV in British Columbia in December 2026. This repository is a cleaned-up reimplementation, tested offline but not yet deployed to that TV. It is not a Samsung or Plex product, and it does not update the TV's time-zone database.

## The problem

British Columbia adopted permanent UTC−07:00 Pacific time in 2026. On an older Tizen TV, the TV settings could be made to show the right clock while the browser runtime and Plex still used the old winter UTC−08:00 offset. Changing the manual time, DST settings, reinstalling Plex and rebooting did not reliably correct the app clock.

Selecting an egress in Phoenix, Arizona (UTC−07:00 year-round), caused the tested TV to use Mountain Standard Time, which has the same UTC offset as the new B.C. Pacific time. Routing the entire TV through that VPN was undesirable; the narrow relay preserved normal local internet and Plex routing.

For other locations, select a VPN region with the **desired offset and seasonal rules**. This is not a universal fix, and a matching offset does not make two regional time zones equivalent for all purposes.

## How it works

```mermaid
flowchart LR
    TV["Samsung TV<br/>Manual DNS: relay"]
    DNS["dnsmasq<br/>One hostname override"]
    RELAY["TCP passthrough<br/>80 + 443"]
    ROUTER["Normal LAN DNS / gateway"]
    VPN["Policy-routed VPN<br/>Matching time zone"]
    SAM["time.samsungcloudsolution.com"]
    APPS["Plex server / normal internet"]
    TV -->|"DNS queries"| DNS
    DNS -->|"Other names"| ROUTER
    DNS -.->|"Time host resolves to relay IP"| TV
    TV -->|"Only time-host connections"| RELAY
    RELAY -->|"Real upstream resolution"| ROUTER
    RELAY -->|"TCP 80 + 443"| VPN
    VPN --> SAM
    TV -->|"Normal app and media traffic"| APPS
```

- The TV uses the container as its DNS server. Only `time.samsungcloudsolution.com` is overridden; other DNS queries go to the router.
- The container has a distinct LAN IP and MAC. The router's VPN policy applies to **that container**, not the TV or the Docker host.
- The relay forwards bytes to the genuine Samsung hostname on TCP 80 and 443. The TV's TLS session remains end-to-end; there is no CA installation, certificate substitution, decrypted HTTPS logging, fake time response or timestamp adjustment.
- The container resolves the real hostname separately via the router; the local DNS override must never be applied to the router or the container's upstream resolver.
- Both relay ports accept connections only from the configured TV IPv4 address. The DNS server is reachable by devices on the local network; do not expose it to the internet or advertise it to the entire LAN.

The original experiment established that an HTTP-only relay was insufficient after a cold boot. A packet capture showed a simultaneous port 443 attempt being refused. Adding HTTPS passthrough, along with VPN egress and the DNS override, restored the correct app clock. The precise HTTPS API and whether Samsung's service or the TV's regional rules determine the offset are still unknown. See [the investigation](INVESTIGATION.md).

## Requirements

- A Samsung TV with the affected behavior and an IPv4 manual DNS setting.
- Linux Docker Engine (including compatible Synology Container Manager versions) with Docker Compose and macvlan support.
- A router capable of policy-selective VPN routing by client IP/MAC. An ASUS RT-AX86U Pro using ASUSWRT VPN Fusion and a Private Internet Access Phoenix endpoint were used in the original setup; neither vendor is required.
- A VPN exit in a region with the correct time offset, and an unused, reserved LAN IPv4 address.
- A wired Docker host/interface that supports multiple MAC addresses; some wireless links, switches and NAS configurations do not.

**Before deployment:** ensure TV firmware, the app and its time settings are up to date. This workaround is for cases where normal settings and supported updates do not resolve the discrepancy. Do not run it on devices or networks you do not administer.

## Installation

All addresses below are examples. Do not copy them blindly. Reserve the TV's current IP in your router before proceeding. The host's existing IP, Docker projects and default routes do not need to change.

### 1. Prepare configuration

Download or clone this repository, then open its directory on the Docker host:

```sh
cp .env.example .env
```

Edit `.env`:

| Variable | Example | Purpose |
| --- | --- | --- |
| `RELAY_IP` | `192.168.50.240` | Unused, reserved LAN IP for the relay |
| `TV_IP` | `192.168.50.25` | Reserved TV IPv4 address |
| `ROUTER_DNS` | `192.168.50.1` | Existing LAN recursive DNS, usually the router |
| `RELAY_MAC` | `02:42:c0:a8:32:f0` | Unique locally administered MAC for the container |
| `MACVLAN_NETWORK` | `tizen-time-net` | Name of dedicated external Docker network |

Ensure the relay address is not already assigned or dynamically allocated to another device. A failed ping alone is **not proof** an address is unused. Check the DHCP lease/reservation table and exclude or reserve the IP for the relay MAC. Never reuse a MAC from an existing device.

### 2. Create the macvlan

Find the LAN interface and subnet on the Docker host:

```sh
ip -4 addr show
ip route show
```

Replace the example subnet, gateway, dedicated relay address and interface in the following command. `eth0` is only an example; a bonded Synology interface might be `bond0`. The network name must match your `.env`.

```sh
sudo docker network create --driver macvlan \
  --subnet 192.168.50.0/24 \
  --gateway 192.168.50.1 \
  --ip-range 192.168.50.240/32 \
  -o parent=eth0 tizen-time-net
```

Do not alter existing networks for other projects. Macvlan isolates the host from its macvlan child by design. Test from another LAN device, not the NAS's own host IP. See the [Docker macvlan documentation](https://docs.docker.com/engine/network/drivers/macvlan/).

### 3. Build and start

```sh
sudo docker compose config
sudo docker compose up -d --build
sudo docker compose ps
sudo docker compose logs --tail 30
```

On a Synology where the default build network cannot reach the Alpine package repositories, use the host network **for the build only**:

```sh
sudo docker build --network host -t tizen-time-relay:local .
sudo docker compose up -d --no-build
```

The running container still uses macvlan. If Compose/Engine rejects service-level `mac_address`, use a sufficiently recent Compose version that supports the network-level `mac_address` option and move that field beneath `networks.time-lan`. Do not remove a stable MAC without updating DHCP and VPN policies.

A healthy container means DNS and both local listening sockets are working. It does **not** prove the VPN is connected, the upstream service is reachable, or the TV has changed its time zone. Docker restarts the container if its main process or supervised DNS/listeners fail. An unhealthy status by itself does not initiate a Docker restart.

### 4. Configure the VPN

Set up your preferred VPN on the router. Assign the relay's IP/MAC to the VPN profile. Leave the TV, router default route, Docker host and all other devices on their existing routes. If your router offers a VPN kill switch scoped to the relay, consider enabling it to avoid silently reverting to non-VPN egress.

Check the relay's apparent location using a public IP lookup from the container (the lookup service will see its VPN egress IP):

```sh
sudo docker exec tizen-time-relay wget -qO- http://ip-api.com/json/
```

Compare with the TV browser or another normally routed device. The relay should report the chosen egress region; the TV should still report its normal location. IP geolocation databases can disagree and do not prove how Samsung classifies a particular address. Do not paste results publicly without removing public IPs.

### 5. Verify DNS before changing the TV

From a **different LAN machine**:

```sh
dig @192.168.50.240 time.samsungcloudsolution.com +short
dig @192.168.50.240 example.com +short
```

The time hostname should return exactly your relay IP, and the unrelated domain should resolve normally.

From the container, the real hostname must not return your relay IP:

```sh
sudo docker exec tizen-time-relay nslookup time.samsungcloudsolution.com
```

If any check fails, stop here. Check the interface, address, router DNS, VPN and local firewall. Do not weaken your existing host firewall broadly; macvlan traffic may bypass ordinary host firewall rules.

### 6. Change DNS on the TV only

- Confirm the TV has its reserved IP.
- In the TV network settings, change the DNS server from automatic to manual and enter the relay's LAN IP. Leave IP/gateway settings and the rest of the network unchanged.
- Select automatic clock mode if available. Avoid compensating with an extra offset unless it is independently necessary; the purpose is to fix the app/runtime offset.
- Perform a true cold reboot rather than a standby cycle.
- Check the TV browser's JavaScript time zone and offset (for example, [BrowserLeaks JavaScript](https://browserleaks.com/javascript)), Plex's clock and normal streaming functionality. Verify that the TV browser still has the normal public internet egress.

Menu paths vary by firmware. The browser may show a different time-zone **name** even when its UTC offset is correct. Allow time for services to initialize and check again after a later cold reboot.

## Troubleshooting and rollback

| Symptom | Check |
| --- | --- |
| TV loses internet or DNS | Check relay status and DNS reachability from another LAN device. Restore automatic DNS immediately if needed. |
| Clock remains wrong | Verify TV IP, VPN egress, both relay ports, and cold reboot. Check for alternate Samsung endpoints, IPv6 or DNS bypass. Different firmware may not use the same mechanism. |
| TV reports the VPN location | Router policy may include the TV itself. Remove the TV from VPN policy, keeping the relay assigned. |
| Works until power cycling | Confirm the router VPN reconnects automatically and the container restarts; check the local health status and VPN egress again. |
| Relay appears unreachable from NAS | Normal macvlan host isolation; test from a separate LAN client. |
| VPN disconnects | Router may fall back to WAN or block relay connections. The time zone may revert at a later sync or reboot. |
| App time correct but TV system clock differs | Native menu clock adjustments may be independent of the application runtime. Avoid hiding a wrong offset with a manual change. |

Useful read-only commands:

```sh
sudo docker compose ps
sudo docker compose logs --tail 50
sudo docker inspect --format '{{.State.Health.Status}}' tizen-time-relay
```

A targeted capture of **only your own TV's relay traffic**, with your actual host interface and addresses substituted, can diagnose connections without decoding their encrypted contents:

```sh
sudo tcpdump -ni eth0 'host 192.168.50.25 and host 192.168.50.240 and (tcp port 80 or tcp port 443)'
```

Do not post raw packet captures, query logs, account information or serial numbers publicly.

**Rollback:** on the TV set DNS back to Automatic first. Then stop the dedicated relay with `sudo docker compose down` and remove its VPN assignment if desired. If the dedicated macvlan is no longer needed and has no other attached containers, remove it using `sudo docker network rm tizen-time-net` (substitute your configured name). Never prune unrelated networks or images. The original time-zone problem may return, but the TV's normal network configuration is restored.

## Security and limitations

- Local IPv4 workaround only; no router-wide DNS change, port publishing or WAN port forwarding. Do not point your router's DNS to this container.
- Use only a trusted LAN, or restrict access with a suitable VLAN/router ACL. A source-IP check is not authentication and does not protect against local IP spoofing. The DNS resolver itself is not restricted to a single client.
- The relay's only configured remote host is the Samsung time service; public IPv4 DNS answers are required. Other services are not proxied. The actual HTTPS requests remain encrypted and validated by the TV as usual.
- HTTP port 80 is already plaintext at the vendor's endpoint; forwarding unchanged does not make it encrypted. The VPN protects that traffic only until it exits the VPN.
- Router IPv6, alternative DNS, hard-coded service addresses, different time-zone rules and vendor changes may bypass or break this workaround.
- Regional naming, schedule interpretation and future time-zone legislation may differ even at the same current UTC offset. This is a compatibility workaround, not a time-zone data patch.
- A cold-boot success was observed on the original setup. This refactored release has not been hardware-tested. Long-term automatic recovery, different models and routers are not established.
- Logs are bounded by the Compose configuration and contain service/connection status only, not request headers, bodies or DNS query histories.

## Testing

Run the offline suite with Python 3.12 or newer:

```sh
python3 -m unittest -v test_relay.py
```

Tests cover input validation, DNS configuration/health-response parsing, unchanged HTTP and opaque binary transport, half-closing TCP connections, unauthorized client blocking, connection limits, failure cleanup and rejection of a private upstream address. They do not require a Samsung TV or make requests to Samsung. These tests do not substitute for a real Docker build/macvlan/VPN deployment.

## Related reports and references

- [B.C. government's 2026 time-change announcement](https://news.gov.bc.ca/releases/2026AG0013-000209).
- [Plex forum: Incorrect time displayed in regions with no seasonal change](https://forums.plex.tv/t/incorrect-time-displayed-on-plex-for-places-where-time-change-no-longer-occurs/945722).
- [Plex forum: Samsung client app clock in Alberta](https://forums.plex.tv/t/samsung-client-app-clock/945678).
- [Docker macvlan driver documentation](https://docs.docker.com/engine/network/drivers/macvlan/).

If you reproduce the behavior, report the TV model, firmware, country/region, observed UTC offset, VPN region, whether both relay ports were used, and whether a cold reboot worked. Sanitized results are welcome. Do not include serial numbers, account credentials or public IPs.

## License

MIT. Samsung, Tizen, Plex, Synology, ASUS and PIA are names of their respective owners. This is an independent community project.
