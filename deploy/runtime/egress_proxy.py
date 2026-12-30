"""Proxy CONNECT từ chối mặc định, chỉ nối tới địa chỉ đã kiểm tra."""

import ipaddress
import json
import re
import select
import socket
import socketserver
import sys
import threading

HEADER_LINE = 8192
HEADER_TOTAL = 32768
HEADER_TIMEOUT = 3
TUNNEL_IDLE = 600  # model có thể im lặng vài phút giữa hai đoạn trả lời
_LOG_LOCK = threading.Lock()


def public_address(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
        denied = (
            "64:ff9b:1::/48",
            "100::/64",
            "2001:db8::/32",
            "3fff::/20",
            "5f00::/16",
            "2001::/32",
            "2002::/16",
            "192.88.99.0/24",
        )
        if any(ip in net for net in map(ipaddress.ip_network, denied) if net.version == ip.version):
            return False
        if isinstance(ip, ipaddress.IPv6Address):
            if "%" in value:
                return False
            if ip.ipv4_mapped:
                return public_address(str(ip.ipv4_mapped))
            if ip in ipaddress.IPv6Network("64:ff9b::/96"):
                return public_address(str(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)))
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return False
        if isinstance(ip, ipaddress.IPv6Address):
            if ip.is_site_local or "%" in value:
                return False
            embedded = ()
            if ip.sixtofour:
                embedded = (ip.sixtofour,)
            elif ip.teredo:
                embedded = ip.teredo
            elif ip.packed[8:12].hex() in ("00005efe", "02005efe"):
                embedded = (ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF),)
            return all(public_address(str(item)) for item in embedded)
        return True
    except ValueError:
        return False


def decision(host, port, allowed):
    with _LOG_LOCK:
        print(json.dumps({"host": host, "port": port, "allowed": allowed}), flush=True)


class Proxy(socketserver.StreamRequestHandler):
    rbufsize = 0

    def handle(self):
        self.connection.settimeout(HEADER_TIMEOUT)
        host = port = upstream = None
        allowed = False
        try:
            line = self.rfile.readline(HEADER_LINE + 1)
            if len(line) > HEADER_LINE:
                raise ValueError
            method, authority, version = line.decode("ascii").strip().split()
            hostname, raw_port = authority.rsplit(":", 1)
            if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", hostname):
                host = hostname.lower()
            if raw_port.isascii() and raw_port.isdecimal() and len(raw_port) <= 5:
                parsed = int(raw_port)
                if 1 <= parsed <= 65535:
                    port = parsed
            if method != "CONNECT" or version != "HTTP/1.1" or host is None or port is None:
                raise ValueError
            try:
                ipaddress.ip_address(host)
            except ValueError:
                pass
            else:
                raise ValueError
            entries = self.server.allowed
            if (host, port) not in entries:
                raise ValueError
            total = len(line)
            for _ in range(100):
                line = self.rfile.readline(HEADER_LINE + 1)
                total += len(line)
                if not line or len(line) > HEADER_LINE or total > HEADER_TOTAL:
                    raise ValueError
                if line == b"\r\n":
                    break
            else:
                raise ValueError
            addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            if (
                not addresses
                or any(not public_address(address[4][0]) for address in addresses)
                and not entries[(host, port)]
            ):
                raise ValueError
            family, kind, proto, _, address = addresses[0]
            upstream = socket.socket(family, kind, proto)
            upstream.settimeout(10)
            upstream.connect(address)
            allowed = True
        except (ValueError, UnicodeError, OSError):
            pass
        decision(host, port, allowed)
        try:
            if not allowed:
                self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            self.wfile.flush()
            self.connection.settimeout(TUNNEL_IDLE)
            upstream.settimeout(TUNNEL_IDLE)
            while True:
                ready, _, _ = select.select((self.connection, upstream), (), (), TUNNEL_IDLE)
                if not ready:
                    return
                for source in ready:
                    data = source.recv(65536)
                    if not data:
                        return
                    (upstream if source is self.connection else self.connection).sendall(data)
        except OSError:
            pass
        finally:
            if upstream is not None:
                upstream.close()


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, address, entries):
        self.allowed = {(entry["host"].lower(), entry["port"]): entry["allow_private"] for entry in entries}
        self.slots = threading.BoundedSemaphore(64)
        super().__init__(address, Proxy)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            decision(None, None, False)
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except RuntimeError:
            self.slots.release()
            decision(None, None, False)
            self.shutdown_request(request)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        pass


if __name__ == "__main__":
    with Server(("0.0.0.0", 3128), json.loads(sys.argv[1])) as server:
        server.serve_forever()
