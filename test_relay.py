"""Offline tests using loopback TCP servers; no TV or vendor calls."""
import asyncio
import os
import socket
import struct
import threading
import tempfile
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, Mock, patch

import relay


class ConfigTests(unittest.TestCase):
    def test_private_addresses_and_dns_scope(self):
        with patch.dict(os.environ, {
            "RELAY_IP": "192.168.50.240",
            "TV_IP": "192.168.50.25",
            "ROUTER_DNS": "192.168.50.1",
        }, clear=True):
            cfg = relay.Config.from_env()
            text = cfg.dnsmasq_config()
            self.assertIn("local=/time.samsungcloudsolution.com/", text)
            self.assertIn("host-record=time.samsungcloudsolution.com,192.168.50.240", text)
            self.assertIn("server=192.168.50.1", text)
            self.assertIn("no-resolv", text)
            self.assertNotIn("log-queries", text)

    def test_invalid_addresses(self):
        for value in ("", "8.8.8.8", "0.0.0.0", "127.0.0.1", "192.168.50.1",
                      "192.168.50.25", "192.168.50.240\nlog-queries", "::1"):
            with self.subTest(value=value), patch.dict(os.environ, {
                "RELAY_IP": value, "TV_IP": "192.168.50.25",
                "ROUTER_DNS": "192.168.50.1"
            }, clear=True):
                with self.assertRaises(ValueError):
                    relay.Config.from_env()


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.seen = []
        self.upstream = await asyncio.start_server(self.echo, "127.0.0.1", 0)
        self.addAsyncCleanup(self.close_server, self.upstream)
        self.target_port = self.upstream.sockets[0].getsockname()[1]
        self.backend_ports = []

    @staticmethod
    async def close_server(server):
        server.close()
        await server.wait_closed()

    async def echo(self, reader, writer):
        try:
            data = await reader.read()
            self.seen.append(data)
            writer.write(b"reply:" + data)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async def connector(self, port):
        self.backend_ports.append(port)
        return await asyncio.open_connection("127.0.0.1", self.target_port)

    async def listen(self, relay_instance, port):
        async def handle(reader, writer):
            await relay_instance.handle(reader, writer, port)
        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        self.addAsyncCleanup(self.close_server, server)
        return server.sockets[0].getsockname()[1]

    async def request(self, bound_port, data):
        reader, writer = await asyncio.open_connection("127.0.0.1", bound_port)
        try:
            writer.write(data)
            await writer.drain()
            writer.write_eof()
            return await asyncio.wait_for(reader.read(), 3)
        finally:
            writer.close()
            await writer.wait_closed()

    async def test_http_and_opaque_tls_bytes_round_trip(self):
        instance = relay.Relay("127.0.0.1", self.connector)
        samples = {
            80: b"GET /openapi/timesync?client=TimeAgent/1.0 HTTP/1.1\r\n"
                b"Host: time.samsungcloudsolution.com\r\n\r\n",
            443: b"\x16\x03\x03" + bytes(range(256)) * 1024,
        }
        for port, data in samples.items():
            bound = await self.listen(instance, port)
            self.assertEqual(await self.request(bound, data), b"reply:" + data)
        self.assertEqual(self.backend_ports, [80, 443])
        self.assertEqual(self.seen, list(samples.values()))

    async def test_unauthorized_client_never_reaches_upstream(self):
        instance = relay.Relay("127.0.0.2", self.connector)
        bound = await self.listen(instance, 443)
        reader, writer = await asyncio.open_connection("127.0.0.1", bound)
        try:
            self.assertEqual(await asyncio.wait_for(reader.read(), 3), b"")
        finally:
            writer.close()
            await writer.wait_closed()
        self.assertEqual(self.backend_ports, [])

    async def test_connection_limit(self):
        instance = relay.Relay("127.0.0.1", self.connector)
        instance.active = relay.MAX_CONNECTIONS
        bound = await self.listen(instance, 80)
        reader, writer = await asyncio.open_connection("127.0.0.1", bound)
        try:
            self.assertEqual(await asyncio.wait_for(reader.read(), 3), b"")
        finally:
            writer.close()
            await writer.wait_closed()
        self.assertEqual(self.backend_ports, [])

    async def test_upstream_failure_closes_client(self):
        instance = relay.Relay("127.0.0.1", AsyncMock(side_effect=OSError("offline")))
        bound = await self.listen(instance, 443)
        reader, writer = await asyncio.open_connection("127.0.0.1", bound)
        try:
            self.assertEqual(await asyncio.wait_for(reader.read(), 3), b"")
        finally:
            writer.close()
            await writer.wait_closed()
        self.assertEqual(instance.active, 0)

    async def test_upstream_private_dns_answer_rejected(self):
        loop = asyncio.get_running_loop()
        fake = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.50.240", 443))]
        with patch.object(loop, "getaddrinfo", AsyncMock(return_value=fake)):
            with self.assertRaises(OSError):
                await relay.upstream_connect(443)


class SupervisorTests(unittest.IsolatedAsyncioTestCase):
    async def test_dns_process_exit_stops_listeners(self):
        cfg = relay.Config("127.0.0.1", "127.0.0.2", "127.0.0.3")
        check = Mock(wait=AsyncMock(return_value=0))
        failed_dns = Mock(wait=AsyncMock(return_value=2), returncode=2)
        with tempfile.TemporaryDirectory() as d:
            with patch.object(relay, "CONFIG_PATH", Path(d) / "dns.conf"), \
                 patch.object(relay, "PORTS", (0, 0)), \
                 patch.object(asyncio, "create_subprocess_exec",
                              AsyncMock(side_effect=[check, failed_dns])):
                with self.assertRaisesRegex(RuntimeError, "required service stopped"):
                    await relay.serve(cfg)


class HealthTests(unittest.TestCase):
    def test_local_dns_and_listeners(self):
        # Use nonprivileged ephemeral ports; replace the UDP socket's connect
        # target while preserving actual DNS encoding and decoding.
        cfg = relay.Config("127.0.0.1", "127.0.0.2", "127.0.0.3")
        dns = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        dns.bind(("127.0.0.1", 0))
        dns.settimeout(2)
        listeners = []
        for _ in range(2):
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            listeners.append(s)
        ports = tuple(s.getsockname()[1] for s in listeners)
        def reply():
            query, address = dns.recvfrom(4096)
            response = query[:2] + struct.pack("!5H", 0x8180, 1, 1, 0, 0)
            response += query[12:] + b"\xc0\x0c"
            response += struct.pack("!HHIH", 1, 1, 0, 4) + socket.inet_aton(cfg.relay_ip)
            dns.sendto(response, address)
        thread = threading.Thread(target=reply, daemon=True)
        thread.start()
        # Patch only the port selection at the UDP connect boundary.
        original = socket.socket.connect
        def connect(sock, address):
            if sock.type == socket.SOCK_DGRAM and address == (cfg.relay_ip, 53):
                address = dns.getsockname()
            return original(sock, address)
        try:
            with patch.object(socket.socket, "connect", connect), patch.object(relay, "PORTS", ports):
                relay.healthcheck(cfg)
        finally:
            thread.join(timeout=2)
            dns.close()
            for listener in listeners:
                listener.close()


if __name__ == "__main__":
    unittest.main()
