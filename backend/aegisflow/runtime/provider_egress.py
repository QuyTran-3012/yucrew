"""Egress HTTPS tự chứa; chỉ phía tin cậy giữ khóa nhà cung cấp."""

import hmac
import json
import re
import socket
import socketserver
import ssl
import sys
import threading
import time
from io import BufferedIOBase
from typing import TYPE_CHECKING, BinaryIO, cast

if TYPE_CHECKING or __package__:
    from .provider_egress_wire import EgressError as EgressError
    from .provider_egress_wire import Limits as Limits
    from .provider_egress_wire import Origin as Origin
    from .provider_egress_wire import (
        Response,
        clean_path,
        framing,
        read_headers,
        resolve,
    )
    from .provider_egress_wire import Trust as Trust
    from .provider_egress_wire import public_address as public_address


class Egress:
    def __init__(
        self,
        origin: Origin,
        key: str,
        style: str,
        paths: tuple[tuple[str, str], ...],
        *,
        trust: Trust | None = None,
        limits: Limits | None = None,
        resolver=socket.getaddrinfo,
    ):
        if style not in ("x-api-key", "bearer") or not re.fullmatch(r"[\x21-\x7e]{1,8192}", key):
            raise EgressError("protocol")
        if (
            not paths
            or len(paths) > 32
            or any(
                m not in ("GET", "POST")
                or clean_path(p, "path_refused") != p
                or not p.startswith(origin.prefix + "/")
                for m, p in paths
            )
        ):
            raise EgressError("path_refused")
        self.origin, self.key, self.style, self.paths = origin, key, style, paths
        self.trust, self.limits, self.resolver = trust or Trust(), limits or Limits(), resolver

    def request(
        self,
        method: str,
        path: str,
        *,
        body: BinaryIO | BufferedIOBase,
        length: int,
        headers: tuple[tuple[str, str], ...] = (),
    ) -> Response:
        if (method, path) not in self.paths or clean_path(path, "path_refused") != path:
            raise EgressError("path_refused", sent=False)
        if not 0 <= length <= self.limits.body:
            raise EgressError("too_large", sent=False)
        framing(tuple((k.lower(), v) for k, v in headers))
        if any(k.lower() == "content-encoding" and v.lower() != "identity" for k, v in headers):
            raise EgressError("protocol", sent=False)
        # Chỉ chuyển những header giao thức cần thiết, không nhận credential từ client.
        safe = tuple(
            (k.lower(), v)
            for k, v in headers
            if k.lower()
            in ("content-type", "accept", "anthropic-version", "anthropic-beta", "user-agent", "openai-beta")
            and len(v) <= (256 if k.lower() == "user-agent" else 4096)  # danh sách beta của CLI rất dài
            and not any(ord(c) < 32 or ord(c) > 126 for c in v)
        )
        connection_tokens = {
            v.strip().lower() for k, value in headers if k.lower() == "connection" for v in value.split(",")
        }
        safe = tuple((k, v) for k, v in safe if k not in connection_tokens)
        if sum(len(k) + len(v) + 4 for k, v in headers) > self.limits.headers:
            raise EgressError("too_large", sent=False)
        start, sock, file, timer = time.monotonic(), None, None, None
        sent = False
        try:
            answers = resolve(
                self.resolver, self.origin.host, self.origin.port, min(self.limits.connect, self.limits.total)
            )
            if not answers or any(
                not public_address(a[4][0]) and a[4][0] not in self.trust.addresses for a in answers
            ):
                raise EgressError("address_refused")
            family, kind, proto, _, address = answers[0]
            sock = socket.socket(family, kind, proto)

            def expire():
                if timer is not None:
                    timer.finished.set()
                try:
                    if sock is not None:
                        sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            remaining = self.limits.total - (time.monotonic() - start)
            if remaining <= 0:
                raise EgressError("timeout")
            timer = threading.Timer(remaining, expire)
            timer.daemon = True
            timer.start()
            sock.settimeout(min(self.limits.connect, remaining))
            sock.connect(address)
            context = ssl.create_default_context()
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            if self.trust.ca_file:
                context.load_verify_locations(self.trust.ca_file)
            sock = context.wrap_socket(sock, server_hostname=self.origin.host, do_handshake_on_connect=False)
            sock.do_handshake()
            sock.settimeout(self.limits.idle)
            credential = (
                ("x-api-key", self.key)
                if self.style == "x-api-key"
                else ("authorization", "Bearer " + self.key)
            )
            outgoing = (
                (
                    "host",
                    self.origin.host if self.origin.port == 443 else f"{self.origin.host}:{self.origin.port}",
                ),
                ("connection", "close"),
                ("content-length", str(length)),
                *safe,
                credential,
            )
            head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in outgoing) + "\r\n"
            if len(head) > self.limits.headers:
                raise EgressError("too_large")
            sent = True
            sock.sendall(head.encode("ascii"))
            left = length
            while left:
                chunk = body.read(min(left, 65536))
                if not chunk or len(chunk) > left:
                    raise EgressError("protocol")
                sock.sendall(chunk)
                left -= len(chunk)
            file = sock.makefile("rb")
            line = file.readline(self.limits.headers + 1)
            if len(line) > self.limits.headers:
                raise EgressError("too_large")
            if not re.fullmatch(rb"HTTP/1\.[01] [2-5][0-9]{2} [^\r\n]*\r\n", line):
                raise EgressError("protocol")
            status = int(line.split(b" ")[1])
            if 300 <= status < 400:
                raise EgressError("redirect_refused")
            response_headers = read_headers(file, self.limits.headers - len(line))
            response_headers = tuple((k, v) for k, v in response_headers if self.key not in v)
            return Response(sock, timer, file, status, response_headers, self.limits.body)
        except ssl.SSLError:
            code = "tls_failed"
        except TimeoutError:
            code = "timeout"
        except OSError:
            code = "timeout" if timer is not None and timer.finished.is_set() else "connect_failed"
        except EgressError as error:
            error.sent = sent
            expired = timer is not None and timer.finished.is_set()
            if timer:
                timer.cancel()
            if file:
                file.close()
            if sock:
                sock.close()
            if expired:
                raise EgressError("timeout", sent=sent) from None
            raise
        if timer:
            timer.cancel()
        if file:
            file.close()
        if sock:
            sock.close()
        raise EgressError(code, sent=sent) from None


class Relay(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, egress: Egress, token: str, *, connections: int = 16):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{32,256}", token):
            raise EgressError("protocol")
        self.egress, self.token = egress, token
        self.slots = threading.BoundedSemaphore(connections)
        super().__init__(address, RelayHandler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except RuntimeError:
            self.slots.release()
            self.shutdown_request(request)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        pass


class RelayHandler(socketserver.StreamRequestHandler):
    def handle(self):
        server = cast(Relay, self.server)
        egress, token = server.egress, server.token
        path, status, sent, received, started = None, "protocol", 0, 0, False
        accepted = False
        self.connection.settimeout(min(egress.limits.idle, egress.limits.total))

        def expire():
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(egress.limits.total, expire)
        timer.daemon = True
        timer.start()
        try:
            line = self.rfile.readline(egress.limits.headers + 1)
            if len(line) > egress.limits.headers:
                raise EgressError("too_large")
            parts = line.decode("ascii").rstrip("\r\n").split(" ")
            if not line.endswith(b"\r\n") or len(parts) != 3 or parts[2] != "HTTP/1.1":
                raise EgressError("protocol")
            method, target, _ = parts
            headers = read_headers(self.rfile, egress.limits.headers - len(line))
            auth = tuple(
                v if k == "x-api-key" else v[7:] if v.startswith("Bearer ") else ""
                for k, v in headers
                if k in ("x-api-key", "authorization")
            )
            if len(auth) != 1 or not hmac.compare_digest(auth[0].encode(), token.encode()):
                raise EgressError("protocol")
            if (method, target) not in egress.paths:
                raise EgressError("path_refused")
            path = target
            length, chunked = framing(headers)
            if chunked:
                raise EgressError("protocol")
            accepted = True
            with egress.request(
                method, target, body=self.rfile, length=length or 0, headers=headers
            ) as reply:
                status, sent = reply.status, length or 0
                self.wfile.write(
                    f"HTTP/1.1 {status} OK\r\nConnection: close\r\nTransfer-Encoding: chunked\r\n".encode()
                )
                for k, v in reply.headers:
                    self.wfile.write(f"{k}: {v}\r\n".encode())
                self.wfile.write(b"\r\n")
                started = True
                for data in reply.chunks():
                    self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                    self.wfile.flush()
                    received += len(data)
                self.wfile.write(b"0\r\n\r\n")
        except (EgressError, OSError, UnicodeError) as error:
            status = str(error) if isinstance(error, EgressError) else "protocol"
            if not started:
                try:
                    code = (
                        403
                        if not accepted
                        else 413
                        if status == "too_large"
                        and locals().get("length", 0)
                        and locals()["length"] > egress.limits.body
                        else 504
                        if status == "timeout"
                        else 502
                    )
                    payload = (
                        json.dumps(
                            {"error": {"type": "relay_error", "message": status}}, separators=(",", ":")
                        ).encode()
                        if code in (502, 504)
                        else b""
                    )
                    self.wfile.write(
                        (
                            f"HTTP/1.1 {code} Error\r\nContent-Length: {len(payload)}\r\n"
                            "Connection: close\r\n\r\n"
                        ).encode()
                        + payload
                    )
                except OSError:
                    pass
        finally:
            timer.cancel()
            print(
                json.dumps(
                    dict(host=egress.origin.host, path=path, status=status, sent=sent, received=received)
                ),
                flush=True,
            )


if __name__ == "__main__":
    config = json.loads(sys.argv[1])
    with open(config["key_file"], encoding="ascii") as source:
        key = source.read().strip()
    trust = Trust(tuple(config.get("test_addresses", ())), config.get("test_ca") or config.get("ca_file"))
    egress = Egress(
        Origin(config["origin"]),
        key,
        config["style"],
        tuple(map(tuple, config["paths"])),
        trust=trust,
        limits=Limits(**config.get("limits", {})),
    )
    with Relay(("0.0.0.0", 3128), egress, config["token"]) as server:
        server.serve_forever()
