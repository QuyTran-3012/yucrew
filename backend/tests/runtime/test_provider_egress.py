import contextlib
import io
import json
import runpy
import socket
import ssl
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from aegisflow.runtime.provider_egress import Egress, EgressError, Origin, Relay, Trust, public_address


@pytest.mark.parametrize(
    "value",
    (
        "http://example.com",
        "https://u@example.com",
        "https://example.com?x",
        "https://example.com#x",
        "https://example.com/a/../b",
        "https://example.com/%2e%2e/b",
        "https://example.com/a\\b",
        "https://example.com\n",
        "https://a..com",
        "https://127.0.0.1",
        "https://[::1]",
        "https://example.com/%2fescape",
    ),
)
def test_origin_rejects_unsafe(value):
    with pytest.raises(EgressError, match="^origin_invalid$"):
        Origin(value)


def test_origin_normalizes():
    assert Origin("https://EXAMPLE.com:443/api/") == Origin("https://example.com/api")
    assert Origin("https://BÜCHER.example") == Origin("https://xn--bcher-kva.example/")


@pytest.mark.parametrize(
    ("address", "allowed"),
    (
        ("8.8.8.8", True),
        ("::ffff:8.8.8.8", True),
        ("64:ff9b::808:808", True),
        ("2606:4700:4700::1111", True),
        ("10.0.0.1", False),
        ("127.0.0.1", False),
        ("169.254.1.1", False),
        ("100.64.0.1", False),
        ("224.0.0.1", False),
        ("ff0e::1", False),
        ("::1", False),
        ("fe80::1", False),
        ("::ffff:10.0.0.1", False),
        ("64:ff9b::a00:1", False),
        ("2002:a00:1::1", False),
        ("2001:0:4136:e378:8000:63bf:f5ff:fffe", False),
        ("::10.0.0.1", False),
        ("2001:4860::5efe:a00:1", False),
        ("2001:4860::200:5efe:a00:1", False),
    ),
)
def test_address_table_and_connect_proxy_parity(address, allowed):
    proxy = runpy.run_path(str(Path(__file__).resolve().parents[3] / "deploy/runtime/egress_proxy.py"))
    assert public_address(address) is allowed
    assert proxy["public_address"](address) is allowed


def certificate_files(directory, *, hostname="provider.test", expired=False):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=2))
        .not_valid_after(now - timedelta(days=1) if expired else now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    ca = directory / "ca.pem"
    ca.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private = directory / "tls-key.pem"
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    return ca, private


@contextlib.contextmanager
def tls_server(directory, *, hostname="provider.test", expired=False):
    ca, private = certificate_files(directory, hostname=hostname, expired=expired)
    received, release, first = [], threading.Event(), threading.Event()

    class TLSHTTPServer(ThreadingHTTPServer):
        location = "https://foreign.test/"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self):
            length = int(self.headers["Content-Length"])
            signal = getattr(self.server, "body_first", None)
            if signal is not None:
                content = self.rfile.read(1)
                signal.set()
                content += self.rfile.read(length - 1)
            else:
                content = self.rfile.read(length)
            received.append((self.path, dict(self.headers), content))
            raw = getattr(self.server, "raw_response", None)
            if raw is not None:
                self.wfile.write(raw)
                return
            if self.path.endswith("redirect"):
                self.send_response(302)
                self.send_header("Location", cast(TLSHTTPServer, self.server).location)
            else:
                self.send_response(200)
            for name, value in self.headers.items():
                self.send_header("Echo-" + name, value)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            try:
                self.wfile.write(b"data: first\n\n")
                self.wfile.flush()
                first.set()
                if self.path.endswith("stream"):
                    release.wait(3)
                self.wfile.write(b"data: second\n\n")
            except OSError:
                pass

    server = TLSHTTPServer(("127.0.0.1", 0), Handler)
    server.location = "https://foreign.test/"
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(ca, private)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield server, ca, received, first, release
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        worker.join(2)


@pytest.fixture
def endpoint(tmp_path):
    with tls_server(tmp_path) as values:
        yield values


def client(endpoint, *, style="x-api-key", **kwargs):
    server, ca, *_ = endpoint
    return Egress(
        Origin(f"https://provider.test:{server.server_port}/api"),
        "key-" + uuid4().hex,
        style,
        (("POST", "/api/check"), ("POST", "/api/redirect"), ("POST", "/api/stream")),
        trust=Trust(("127.0.0.1",), str(ca)),
        resolver=lambda *_args, **_kw: socket.getaddrinfo(
            "127.0.0.1", server.server_port, type=socket.SOCK_STREAM
        ),
        **kwargs,
    )


def send(egress, path="/api/check", **kwargs):
    return egress.request("POST", path, body=io.BytesIO(b"{}"), length=2, **kwargs)


@pytest.mark.parametrize("proxy", (False, True))
@pytest.mark.parametrize("style", ("x-api-key", "bearer"))
def test_tls_key_headers_and_proxy_environment(endpoint, monkeypatch, capsys, proxy, style):
    if proxy:
        for variable in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
            monkeypatch.setenv(variable, "http://127.0.0.1:1")
    egress = client(endpoint, style=style)
    with send(
        egress,
        headers=(
            ("Cookie", "cookie"),
            ("Authorization", "Bearer client"),
            ("X-Api-Key", "client"),
            ("Connection", "X-Remove"),
            ("X-Remove", "bad"),
        ),
    ) as reply:
        assert b"first" in b"".join(reply.chunks())
        hidden = egress.key not in repr(reply.headers)
        assert hidden
        assert not any(name.lower().startswith("echo-") for name, _ in reply.headers)
    headers = endpoint[2][0][1]
    header = "x-api-key" if style == "x-api-key" else "authorization"
    expected = egress.key if style == "x-api-key" else "Bearer " + egress.key
    key_matches = next(v for k, v in headers.items() if k.lower() == header) == expected
    assert key_matches
    removed = ("cookie", "x-remove", "authorization" if style == "x-api-key" else "x-api-key")
    assert not any(name.lower() in removed for name in headers)
    hidden = egress.key not in capsys.readouterr().out
    assert hidden


@pytest.mark.parametrize("location", ("https://foreign.test/", "/api/check"))
def test_all_redirects_refused(endpoint, location):
    endpoint[0].location = location
    with pytest.raises(EgressError, match="^redirect_refused$"):
        send(client(endpoint), "/api/redirect")
    assert len(endpoint[2]) == 1


@pytest.mark.parametrize("fault", ("hostname", "expired", "ca"))
def test_tls_fault_sends_no_key(tmp_path, fault):
    with tls_server(
        tmp_path,
        hostname="wrong.test" if fault == "hostname" else "provider.test",
        expired=fault == "expired",
    ) as endpoint:
        egress = client(endpoint)
        if fault == "ca":
            egress.trust = Trust(("127.0.0.1",), None)
        with pytest.raises(EgressError, match="^tls_failed$"):
            send(egress)
        assert endpoint[2] == []


@pytest.mark.parametrize(
    "answers", ((), ("10.0.0.1",), ("::ffff:10.0.0.1",), ("127.0.0.1", "8.8.8.8"), ("64:ff9b::a00:1",))
)
def test_rebinding_next_connection_refused_before_key(endpoint, answers, monkeypatch):
    egress = client(endpoint)
    egress.trust = Trust((), str(endpoint[1]))
    connect, connected = socket.socket.connect, []
    public = "11.213.250.2"

    def local_wire(sock, address):
        if address[1] == egress.origin.port:
            assert address[0] in (public, "127.0.0.1")
            connected.append(address)
            address = ("127.0.0.1", address[1])
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", local_wire)
    egress.resolver = lambda *_args, **_kw: (
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (public, egress.origin.port)),
    )
    with send(egress) as response:
        tuple(response.chunks())
    before = len(endpoint[2])
    egress.trust = Trust((), str(endpoint[1]))
    egress.resolver = lambda *_args, **_kw: tuple(
        (
            socket.AF_INET6 if ":" in ip else socket.AF_INET,
            socket.SOCK_STREAM,
            6,
            "",
            (ip, egress.origin.port),
        )
        for ip in answers
    )
    with pytest.raises(EgressError, match="^address_refused$"):
        send(egress)
    assert len(endpoint[2]) == before
    assert connected == [(public, egress.origin.port)]
    token = uuid4().hex
    with relay_server(egress, token) as relay:
        with socket.create_connection(("127.0.0.1", relay.server_address[1]), 1) as conn:
            conn.sendall(
                (f"POST /api/check HTTP/1.1\r\nx-api-key: {token}\r\nContent-Length: 0\r\n\r\n").encode()
            )
            assert b"502" in conn.recv(1024)
    assert len(endpoint[2]) == before
    assert connected == [(public, egress.origin.port)]


@pytest.mark.parametrize(
    "path",
    ("/api/other", "/api%2fcheck", "https://provider.test/api/check", "/api/../api/check", "/api/check?x=1"),
)
def test_path_refused_without_dns(endpoint, path):
    egress = client(endpoint)
    egress.resolver = lambda *_args, **_kw: pytest.fail("Không được phân giải DNS")
    with pytest.raises(EgressError, match="^path_refused$"):
        send(egress, path)


@contextlib.contextmanager
def relay_server(egress, token, **kwargs):
    with Relay(("127.0.0.1", 0), egress, token, **kwargs) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join(2)


@pytest.mark.parametrize("credential", ("missing", "wrong", "bearer", "key"))
def test_relay_token_and_streaming(endpoint, capsys, credential):
    egress, token = client(endpoint), uuid4().hex
    with relay_server(egress, token) as server:
        with socket.create_connection(("127.0.0.1", server.server_address[1]), 2) as conn:
            conn.settimeout(2)
            auth = {
                "missing": "",
                "wrong": "x-api-key: wrong\r\n",
                "bearer": f"Authorization: Bearer {token}\r\n",
                "key": f"x-api-key: {token}\r\n",
            }[credential]
            conn.sendall(
                (
                    "POST /api/stream HTTP/1.1\r\nHost: relay\r\n" + auth + "Content-Length: 2\r\n\r\n{}"
                ).encode()
            )
            file = conn.makefile("rb")
            status = file.readline()
            if credential in ("missing", "wrong"):
                assert b"403" in status
                assert endpoint[2] == []
            else:
                assert b"200" in status
                while file.readline() != b"\r\n":
                    pass
                assert int(file.readline().strip(), 16) == len(b"data: first\n\n")
                assert file.read(len(b"data: first\n\n")) == b"data: first\n\n"
                assert file.read(2) == b"\r\n"
                assert not endpoint[4].is_set()
                endpoint[4].set()
                assert b"second" in file.read()
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert set(json.loads(lines[0])) == {"host", "path", "status", "sent", "received"}
    hidden = egress.key not in lines[0] and token not in lines[0]
    assert hidden


@pytest.mark.parametrize(
    "extra", ("Content-Length: 2\r\nTransfer-Encoding: chunked", "Content-Length: 2\r\nContent-Length: 2")
)
def test_smuggling_refused_before_dns(endpoint, extra):
    egress, token = client(endpoint), uuid4().hex
    egress.resolver = lambda *_args, **_kw: pytest.fail("Không được phân giải DNS")
    with relay_server(egress, token) as server:
        with socket.create_connection(("127.0.0.1", server.server_address[1]), 2) as conn:
            conn.sendall((f"POST /api/check HTTP/1.1\r\nx-api-key: {token}\r\n{extra}\r\n\r\n{{}}").encode())
            assert b"403" in conn.recv(1024)
    assert endpoint[2] == []


def test_total_timeout_interrupts_stream(endpoint):
    from aegisflow.runtime.provider_egress import Limits

    egress = client(endpoint, limits=Limits(total=0.15, idle=2))
    with send(egress, "/api/stream") as response:
        chunks = response.chunks()
        assert b"first" in next(chunks)
        with pytest.raises(EgressError, match="^timeout$"):
            next(chunks)


def test_idle_timeout_interrupts_stream(endpoint):
    from aegisflow.runtime.provider_egress import Limits

    egress = client(endpoint, limits=Limits(total=2, idle=0.1))
    with send(egress, "/api/stream") as response:
        chunks = response.chunks()
        assert b"first" in next(chunks)
        with pytest.raises(EgressError, match="^timeout$"):
            next(chunks)


@pytest.mark.parametrize("case", ("body", "headers"))
def test_limits_before_dns(endpoint, case):
    from aegisflow.runtime.provider_egress import Limits

    egress = client(endpoint, limits=Limits(body=1 if case == "body" else 100, headers=128))
    egress.resolver = lambda *_args, **_kw: pytest.fail("Không được phân giải DNS")
    with pytest.raises(EgressError, match="^too_large$"):
        send(egress, headers=(("Accept", "a" * 129),) if case == "headers" else ())
    assert endpoint[2] == []


def test_dns_deadline_and_single_lookup(endpoint):
    from aegisflow.runtime.provider_egress import Limits

    release, calls = threading.Event(), []
    egress = client(endpoint, limits=Limits(connect=0.1, total=1))
    original = egress.resolver

    def blocked(*args, **kw):
        calls.append(1)
        release.wait(2)
        return original(*args, **kw)

    egress.resolver = blocked
    try:
        with pytest.raises(EgressError, match="^timeout$"):
            send(egress)
        assert len(calls) == 1
        assert endpoint[2] == []
    finally:
        release.set()


def test_relay_connection_bound_and_header_deadline(endpoint):
    import time

    from aegisflow.runtime.provider_egress import Limits

    egress = client(endpoint, limits=Limits(idle=0.4, total=1))
    clients = []
    with relay_server(egress, uuid4().hex, connections=2) as server:
        try:
            for _ in range(2):
                clients.append(socket.create_connection(("127.0.0.1", server.server_address[1]), 1))
            end = time.monotonic() + 1
            while server.slots._value:
                assert time.monotonic() < end
                time.sleep(0.005)
            with socket.create_connection(("127.0.0.1", server.server_address[1]), 1) as refused:
                refused.settimeout(1)
                assert refused.recv(1) == b""
            clients[0].settimeout(1)
            assert b"403" in clients[0].recv(1024)
        finally:
            for conn in clients:
                conn.close()
    assert endpoint[2] == []


@pytest.mark.parametrize("target", ("/api%2fcheck", "https://provider.test/api/check", "/api/other"))
def test_relay_path_refused_without_network(endpoint, target):
    egress, token = client(endpoint), uuid4().hex
    egress.resolver = lambda *_args, **_kw: pytest.fail("Không được phân giải DNS")
    with relay_server(egress, token) as server:
        with socket.create_connection(("127.0.0.1", server.server_address[1]), 1) as conn:
            conn.sendall(
                (f"POST {target} HTTP/1.1\r\nx-api-key: {token}\r\nContent-Length: 0\r\n\r\n").encode()
            )
            assert b"403" in conn.recv(1024)
    assert endpoint[2] == []


def test_checked_address_is_pinned_and_resolved_once(endpoint):
    egress = client(endpoint)
    lookup, calls = egress.resolver, []

    def once(*args, **kw):
        calls.append(1)
        assert len(calls) == 1
        return lookup(*args, **kw)

    egress.resolver = once
    with send(egress) as response:
        tuple(response.chunks())
    assert len(calls) == 1 and len(endpoint[2]) == 1


def test_provider_and_proxy_share_exact_address_predicate():
    import inspect

    from aegisflow.runtime import provider_egress_wire

    proxy = Path(__file__).resolve().parents[3] / "deploy/runtime/egress_proxy.py"
    predicate = inspect.getsource(provider_egress_wire.public_address).strip()
    assert predicate in proxy.read_text()


@pytest.mark.parametrize(
    "response",
    (
        b"HTTP/1.1 200 OK\r\nX-Big: " + b"x" * 33000 + b"\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\nTransfer-Encoding: chunked\r\n\r\n",
    ),
)
def test_response_header_limit_and_smuggling(endpoint, response):
    endpoint[0].raw_response = response
    with pytest.raises(EgressError, match="^(too_large|protocol)$"):
        send(client(endpoint))


def test_chunked_response_stream(endpoint):
    endpoint[
        0
    ].raw_response = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\none\r\n3\r\ntwo\r\n0\r\n\r\n"
    with send(client(endpoint)) as response:
        assert b"".join(response.chunks()) == b"onetwo"


def test_response_connection_named_headers_are_removed(endpoint):
    endpoint[0].raw_response = (
        b"HTTP/1.1 200 OK\r\nConnection: content-type\r\nContent-Type: text/plain\r\n"
        b"Set-Cookie: untrusted\r\nContent-Length: 2\r\n\r\nok"
    )
    with send(client(endpoint)) as reply:
        assert reply.headers == ()
        assert b"".join(reply.chunks()) == b"ok"


def test_request_body_is_sent_before_next_chunk_is_read(endpoint):
    first = threading.Event()
    endpoint[0].body_first = first

    class Body(io.BytesIO):
        reads = 0

        def read(self, size: int | None = -1) -> bytes:
            if self.reads:
                assert first.wait(2)
            self.reads += 1
            return super().read(min(size, 4096) if size is not None and size >= 0 else 4096)

    body = Body(b"a" * 8192)
    egress = client(endpoint)
    with egress.request("POST", "/api/check", body=body, length=8192) as reply:
        tuple(reply.chunks())
    assert body.reads == 2
    assert len(endpoint[2][0][2]) == 8192


def relay_call(server, token, path="/api/check", headers=None):
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=3)
    conn.request("POST", path, b"{}", {"x-api-key": token, **(headers or {})})
    return conn, conn.getresponse()


def test_relay_provider_failure_is_bad_gateway(endpoint):
    egress, token = client(endpoint), uuid4().hex
    egress.resolver = lambda *_a, **_k: ()
    with relay_server(egress, token) as server:
        conn, reply = relay_call(server, token)
        assert reply.status == 502
        assert json.loads(reply.read()) == {"error": {"type": "relay_error", "message": "address_refused"}}
        conn.close()


@pytest.mark.parametrize("framing", (b"Content-Length: 9", b"Transfer-Encoding: chunked"))
def test_relay_truncated_body_is_incomplete(endpoint, framing):
    import http.client

    endpoint[0].raw_response = b"HTTP/1.1 200 OK\r\n" + framing + b"\r\n\r\n3\r\none\r\n"
    token = uuid4().hex
    with relay_server(client(endpoint), token) as server:
        conn, reply = relay_call(server, token)
        with pytest.raises(http.client.IncompleteRead):
            reply.read()
        conn.close()


def test_relay_response_headers_and_encoding(endpoint):
    endpoint[0].raw_response = (
        b'HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset="utf-8"\r\n'
        b"Retry-After: 3\r\nX-RateLimit-Remaining: 4\r\nRequest-Id: abc\r\nContent-Length: 2\r\n\r\nok"
    )
    token = uuid4().hex
    with relay_server(client(endpoint), token) as server:
        conn, reply = relay_call(server, token)
        assert reply.getheader("content-type") == 'text/plain; charset="utf-8"'
        assert reply.getheader("retry-after") == "3"
        assert reply.getheader("x-ratelimit-remaining") == "4"
        assert reply.getheader("request-id") == "abc"
        assert reply.read() == b"ok"
        conn.close()
    endpoint[0].raw_response = b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n\r\nx"
    with pytest.raises(EgressError, match="^protocol$"):
        send(client(endpoint))


def test_fixed_query_and_request_headers(endpoint):
    egress = client(endpoint)
    egress.paths = (("POST", "/api/check?beta=true"),)
    token = uuid4().hex
    with relay_server(egress, token) as server:
        conn, reply = relay_call(
            server, token, "/api/check?beta=true", {"User-Agent": "example", "OpenAI-Beta": "v1"}
        )
        assert reply.status == 200
        reply.read()
        conn.close()
        conn, reply = relay_call(server, token, "/api/check?beta=false")
        assert reply.status == 403
        conn.close()
    assert endpoint[2][0][1]["user-agent"] == "example"
    assert endpoint[2][0][1]["openai-beta"] == "v1"
    with pytest.raises(EgressError, match="^protocol$"):
        send(client(endpoint), headers=(("content-encoding", "gzip"),))


def test_provider_relay_default_limits():
    from aegisflow.runtime.network import ProviderRelay

    relay = ProviderRelay(
        origin="https://provider.test",
        key_file=Path("/tmp/key"),
        token=uuid4().hex,
        style="bearer",
        paths=(("POST", "/v1/messages"),),
    )
    assert relay.limits.idle == 600
    assert relay.limits.total == 3600
    assert relay.limits.body == 32 * 1024 * 1024


@pytest.mark.parametrize(
    "address",
    (
        "64:ff9b:1::1",
        "100::1",
        "2001:db8::1",
        "3fff::1",
        "5f00::1",
        "192.88.99.1",
        "2001::808:808",
        "2002:808:808::1",
    ),
)
def test_explicit_special_addresses_refused(address):
    proxy = runpy.run_path(str(Path(__file__).resolve().parents[3] / "deploy/runtime/egress_proxy.py"))
    assert not public_address(address)
    assert not proxy["public_address"](address)


def test_relay_allows_silence_beyond_short_idle(endpoint):
    from aegisflow.runtime.provider_egress import Limits

    egress, token = client(endpoint, limits=Limits(idle=0.8, total=2)), uuid4().hex
    with relay_server(egress, token) as server:
        conn, reply = relay_call(server, token, "/api/stream")
        assert reply.read(len(b"data: first\n\n")) == b"data: first\n\n"
        release = threading.Timer(0.2, endpoint[4].set)
        release.start()
        assert b"second" in reply.read()
        release.join()
        conn.close()


def test_long_beta_list_reaches_provider(endpoint):
    beta = ",".join(f"feature-{i}-2026-01-01" for i in range(40))
    with send(client(endpoint), headers=(("Anthropic-Beta", beta),)) as reply:
        assert b"first" in b"".join(reply.chunks())
    sent = {name.lower(): value for name, value in endpoint[2][0][1].items()}
    assert sent["anthropic-beta"] == beta
