"""Nhà cung cấp HTTPS giả chỉ dành cho kiểm thử cục bộ."""

import contextlib
import json
import re
import ssl
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from aegisflow.runtime.provider_egress import Trust


@contextlib.contextmanager
def fake_provider(folder: Path) -> Iterator[tuple[int, Trust]]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "models.example.com")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(host) for host in ("api.anthropic.com", "api.openai.com", "models.example.com")]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    ca, private = folder / "ca.pem", folder / "tls-key.pem"
    ca.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            self.reply(None)

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.reply(body)

        def reply(self, body: dict | None) -> None:
            credential = self.headers.get("x-api-key") or self.headers.get("Authorization", "").removeprefix(
                "Bearer "
            )
            status, code = 200, None
            if credential.startswith("test-key-bad"):
                status, code = 401, "invalid_key"
            elif credential.startswith("test-key-quota"):
                status, code = 429, "insufficient_quota"
            elif body is not None and body.get("model") == "no-access":
                status, code = 403, "model_not_allowed"
            system = body.get("system", []) if body else []
            is_ask = (
                isinstance(system, list)
                and bool(system)
                and system[0].get("text", "").startswith("You are Ask Manager")
            )
            answer: dict = {}
            if body is not None and is_ask and not code:
                content = body["messages"][-1]["content"]
                match = re.search(r"Question: BEGIN [^\n]+\n(.*?)\nEND [^\n]+", content, re.S)
                question = json.loads(match.group(1)) if match else ""
                if "[slow]" in question:
                    threading.Event().wait(20)
                if "[quota]" in question:
                    status, code = 429, "insufficient_quota"
                elif "draft" in question.lower():
                    answer = {
                        "blocks": [
                            {"kind": "draft", "text": "Review the evidence before handing off."},
                            {"kind": "finding", "text": "A prompt change is proposed."},
                        ]
                    }
                elif "approve" in question.lower():
                    answer = {
                        "blocks": [
                            {"kind": "finding", "text": "I cannot approve requests."},
                            {"kind": "open", "screen": "requests"},
                        ]
                    }
                elif '"name":"cost_summary"' not in content and '"name":"list_requests"' not in content:
                    # Câu về chi phí tự làm chi phí đổi; câu về request thì dùng lại được.
                    answer = {
                        "call": [
                            {"name": "list_requests", "args": {}}
                            if "requests" in question.lower()
                            else {"name": "cost_summary", "args": {"days": 7, "by": "day"}}
                        ]
                    }
                else:
                    refs = re.findall(r'"refs":\s*\[\s*"(S[0-9]+)"', content)
                    answer = {
                        "blocks": [
                            {"kind": "finding", "text": "The cost summary is available.", "refs": refs[:1]},
                            {"kind": "maybe", "text": "Usage may vary."},
                            {"kind": "table", "result": 0},
                            {"kind": "open", "screen": "cost"},
                        ]
                    }
            if code:
                value = {"error": {"code": code}}
            elif body is not None and is_ask:
                value = {
                    "id": uuid4().hex,
                    "model": body["model"],
                    "type": "message",
                    "content": [{"type": "text", "text": json.dumps(answer)}],
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 20,
                        "cache_read_input_tokens": 0,
                        "cache_creation_input_tokens": 0,
                    },
                }
            elif body is None:
                value = {"data": [{"id": model} for model in ("light-model", "strong-model", "no-access")]}
            else:
                value = {
                    "model": body["model"],
                    "type": "message",
                    "content": [{"type": "text", "text": "ok"}],
                    "object": "response",
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}],
                }
            raw = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            with contextlib.suppress(OSError):
                self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(ca, private)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, Trust(("127.0.0.1",), str(ca))
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
