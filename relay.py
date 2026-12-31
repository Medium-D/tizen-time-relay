"""Single-TV, fixed-destination TCP relay and DNS supervisor.

No third-party Python packages, TLS termination, request rewriting, or payload logs.
"""
import asyncio
import ipaddress
import logging
import os
from pathlib import Path
import secrets
import signal
import socket
import struct
import sys
from dataclasses import dataclass

HOST = "time.samsungcloudsolution.com"
PORTS = (80, 443)
CONNECT_TIMEOUT = 15
IDLE_TIMEOUT = 120
MAX_CONNECTIONS = 32
LOG = logging.getLogger("tizen-time-relay")
CONFIG_PATH = Path("/tmp/tizen-time-dnsmasq.conf")


@dataclass(frozen=True)
class Config:
    relay_ip: str
    tv_ip: str
    router_dns: str

    @classmethod
    def from_env(cls):
        values = []
        for name in ("RELAY_IP", "TV_IP", "ROUTER_DNS"):
            raw = os.environ.get(name, "")
            try:
                ip = ipaddress.IPv4Address(raw)
            except ValueError as exc:
                raise ValueError(f"{name} must be an IPv4 address") from exc
            if not any(ip in ipaddress.IPv4Network(net) for net in (
                "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"
            )):
                raise ValueError(f"{name} must be a private LAN IPv4 address")
            values.append(str(ip))
        if len(set(values)) != 3:
            raise ValueError("RELAY_IP, TV_IP and ROUTER_DNS must be distinct")
        return cls(*values)

    def dnsmasq_config(self):
        return f"""port=53
listen-address={self.relay_ip}
bind-interfaces
no-resolv
no-hosts
server={self.router_dns}
local=/{HOST}/
host-record={HOST},{self.relay_ip}
cache-size=1000
log-facility=-
"""


async def upstream_connect(port):
    """Resolve afresh using Docker's configured upstream DNS, never local DNS."""
    loop = asyncio.get_running_loop()
    results = await loop.getaddrinfo(
        HOST, port, family=socket.AF_INET, type=socket.SOCK_STREAM
    )
    public_ips = list(dict.fromkeys(
        item[4][0] for item in results
        if ipaddress.IPv4Address(item[4][0]).is_global
        and not ipaddress.IPv4Address(item[4][0]).is_multicast
    ))
    if not public_ips:
        raise OSError("Upstream did not resolve to a public IPv4 address")
    for address in public_ips:
        try:
            return await asyncio.open_connection(address, port)
        except OSError:
            continue
    raise OSError("Could not connect to the Samsung time service")


async def copy_stream(reader, writer):
    """Forward bytes unchanged; preserve TCP half-close."""
    while True:
        data = await asyncio.wait_for(reader.read(65536), timeout=IDLE_TIMEOUT)
        if not data:
            if writer.can_write_eof():
                writer.write_eof()
                await asyncio.wait_for(writer.drain(), timeout=IDLE_TIMEOUT)
            return
        writer.write(data)
        await asyncio.wait_for(writer.drain(), timeout=IDLE_TIMEOUT)


class Relay:
    def __init__(self, tv_ip, connector=upstream_connect):
        self.tv_ip = tv_ip
        self.connector = connector
        self.active = 0

    async def handle(self, reader, writer, port):
        peer = writer.get_extra_info("peername")
        upstream_writer = None
        tasks = []
        counted = False
        try:
            if not peer or peer[0] != self.tv_ip:
                return
            if self.active >= MAX_CONNECTIONS:
                LOG.warning("Connection limit reached on port %s", port)
                return
            self.active += 1
            counted = True
            upstream_reader, upstream_writer = await asyncio.wait_for(
                self.connector(port), timeout=CONNECT_TIMEOUT
            )
            LOG.info("TCP %s relay connected", port)
            tasks = [
                asyncio.create_task(copy_stream(reader, upstream_writer)),
                asyncio.create_task(copy_stream(upstream_reader, writer)),
            ]
            await asyncio.gather(*tasks)
        except (OSError, asyncio.TimeoutError) as exc:
            LOG.warning("TCP %s relay ended: %s", port, type(exc).__name__)
        finally:
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            for stream in (writer, upstream_writer):
                if stream is not None:
                    stream.close()
            for stream in (writer, upstream_writer):
                if stream is not None:
                    try:
                        await asyncio.wait_for(stream.wait_closed(), timeout=2)
                    except (OSError, asyncio.TimeoutError):
                        pass
            if counted:
                self.active -= 1


async def serve(config):
    """Exit on a DNS or listener failure so Docker can restart all services."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    servers, watchers = [], []
    clients = set()
    dns = None
    relay = Relay(config.tv_ip)
    try:
        CONFIG_PATH.write_text(config.dnsmasq_config(), encoding="ascii")
        test = await asyncio.create_subprocess_exec(
            "dnsmasq", "--test", f"--conf-file={CONFIG_PATH}"
        )
        if await test.wait():
            raise RuntimeError("dnsmasq configuration rejected")
        for port in PORTS:
            async def handle(reader, writer, port=port):
                task = asyncio.current_task()
                clients.add(task)
                try:
                    await relay.handle(reader, writer, port)
                finally:
                    clients.discard(task)

            servers.append(await asyncio.start_server(handle, config.relay_ip, port))
        dns = await asyncio.create_subprocess_exec(
            "dnsmasq", "--keep-in-foreground", f"--conf-file={CONFIG_PATH}"
        )
        watchers = [
            asyncio.create_task(stop.wait()),
            asyncio.create_task(dns.wait()),
            *(asyncio.create_task(server.serve_forever()) for server in servers),
        ]
        LOG.info("Listening for DNS and TCP 80/443; one TV is authorized")
        done, _ = await asyncio.wait(watchers, return_when=asyncio.FIRST_COMPLETED)
        if watchers[0] not in done:
            raise RuntimeError("A required service stopped unexpectedly")
    finally:
        for server in servers:
            server.close()
        pending = list(clients)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for server in servers:
            await server.wait_closed()
        for task in watchers:
            task.cancel()
        if watchers:
            await asyncio.gather(*watchers, return_exceptions=True)
        if dns is not None and dns.returncode is None:
            try:
                dns.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(dns.wait(), timeout=3)
            except asyncio.TimeoutError:
                dns.kill()
                await dns.wait()


def healthcheck(config):
    """Check local DNS override and both listening sockets, not VPN/upstream."""
    transaction = secrets.randbits(16)
    question = b"".join(bytes([len(label)]) + label.encode("ascii")
                        for label in HOST.split(".")) + b"\0"
    request = struct.pack("!6H", transaction, 0x0100, 1, 0, 0, 0)
    request += question + struct.pack("!2H", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(1)
        sock.connect((config.relay_ip, 53))
        sock.send(request)
        answer = sock.recv(4096)
    if len(answer) < 12:
        raise OSError("Short DNS response")
    xid, flags, questions, answers, _, _ = struct.unpack("!6H", answer[:12])
    if xid != transaction or not flags & 0x8000 or flags & 0x000F:
        raise OSError("DNS query failed")
    # dnsmasq serves this local A record directly. A valid response contains
    # the original question and an A answer with our four-byte address.
    if questions != 1 or not answers:
        raise OSError("DNS override is missing")
    offset = 12 + len(question) + 4
    found = False
    for _ in range(answers):
        while offset < len(answer):
            length = answer[offset]
            if length & 0xC0 == 0xC0:
                offset += 2
                break
            offset += 1 + length
            if length == 0:
                break
        rtype, rclass, _, size = struct.unpack_from("!HHIH", answer, offset)
        offset += 10
        if (rtype, rclass, size) == (1, 1, 4):
            found |= answer[offset:offset + size] == socket.inet_aton(config.relay_ip)
        offset += size
    if not found:
        raise OSError("DNS did not return the relay address")
    for port in PORTS:
        with socket.create_connection((config.relay_ip, port), timeout=1):
            pass


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        config = Config.from_env()
        if sys.argv[1:] == ["--healthcheck"]:
            healthcheck(config)
        elif not sys.argv[1:]:
            asyncio.run(serve(config))
        else:
            raise ValueError("Unknown arguments")
    except (OSError, ValueError, RuntimeError, struct.error) as exc:
        LOG.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
