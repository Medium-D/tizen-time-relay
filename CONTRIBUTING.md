# Reporting test results

This is an experimental workaround, not a vendor-supported fix. Please include:

- TV model, firmware and OS/browser version where known.
- Country/region and desired UTC offset.
- Whether native TV time, browser/runtime time and Plex time agree.
- Router/VPN setup, VPN exit region (not its IP), and DNS/port 80/443 behavior.
- Whether the original problem returns after a cold reboot or a VPN outage.
- Whether normal local playback and other services still work.

Remove all public IPs, MAC addresses, serial numbers, account IDs, credentials and personal details from logs. Do not submit decrypted TLS traffic or private keys.

For code changes, run `python3 -m unittest -v test_relay.py` and describe any hardware validation separately. Keep forwarding fixed to the vendor time hostname; avoid adding broad DNS overrides, TLS interception or payload logging.
