"""Provider OAuth/model và DNS giả; chỉ ghi metadata của thí nghiệm L1A."""

import json
import secrets
import socket
import ssl
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path("/out")
LOCK = threading.Lock()
STATE = {}


def invented(kind):
    return "-".join(("sk", "ant", kind, "FAKE", secrets.token_hex(16)))


def reset(settings):
    with LOCK:
        STATE.clear()
        STATE.update(
            access=settings["access"],
            refresh=settings["refresh"],
            used=set(),
            calls=0,
            issued=False,
            hold=settings.get("hold", 0),
            phase=settings.get("phase", "after"),
            events=[],
        )
    for name in ("entered", "consumed", "model", "release", "abort", "aborted"):
        (ROOT / name).unlink(missing_ok=True)


def record(kind, peer=None, outcome=None, **metadata):
    event = dict(time=time.monotonic(), kind=kind, container=peer, outcome=outcome, **metadata)
    with LOCK:
        STATE["events"].append(event)
        with (ROOT / "events.jsonl").open("a") as stream:
            stream.write(json.dumps(event) + "\n")


def hold(phase):
    if STATE["phase"] != phase:
        return
    deadline = time.monotonic() + STATE["hold"]
    while time.monotonic() < deadline and not (ROOT / "release").exists():
        time.sleep(0.02)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def reply(self, status, body):
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())
        except OSError:
            pass

    def do_GET(self):
        record("http", self.client_address[0], "unhandled", path=self.path.split("?")[0])
        self.reply(404, {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or "{}")
        peer = self.client_address[0]
        if self.path == "/reset" and self.client_address[0] == "127.0.0.1":
            reset(body)
            self.reply(200, {})
            return
        if self.path == "/v1/oauth/token":
            with LOCK:
                STATE["calls"] += 1
                first = STATE["calls"] == 1
            record("refresh_enter", peer)
            (ROOT / "entered").touch()
            if first:
                hold("before")
                if STATE["phase"] == "before" and (ROOT / "abort").exists():
                    record("refresh_abort", peer, "not_consumed")
                    (ROOT / "aborted").touch()
                    self.reply(503, {})
                    return
            with LOCK:
                token = body.get("refresh_token")
                valid = token == STATE["refresh"] and token not in STATE["used"]
                if valid:
                    STATE["used"].add(token)
                    STATE["access"] = invented("oat01")
                    STATE["refresh"] = invented("ort01")
                    STATE["issued"] = True
                    response = dict(
                        access_token=STATE["access"],
                        refresh_token=STATE["refresh"],
                        expires_in=3600,
                        token_type="Bearer",
                        scope="user:inference user:profile",
                    )
                else:
                    response = {"error": "invalid_grant"}
            record("refresh_consume", peer, "ok" if valid else "invalid_grant")
            (ROOT / "consumed").touch()
            if first:
                hold("after")
            self.reply(200 if valid else 400, response)
            record("refresh_reply", peer, "ok" if valid else "invalid_grant")
            return
        if self.path.startswith("/v1/messages"):
            with LOCK:
                valid = STATE["issued"] and self.headers.get("Authorization") == "Bearer " + STATE["access"]
            record("model", peer, "ok" if valid else "unauthorized")
            (ROOT / "model").touch()
            if not valid:
                self.reply(
                    401, {"type": "error", "error": {"type": "authentication_error", "message": "expired"}}
                )
                return
            hold("model")
            message = dict(
                id="msg_fake",
                type="message",
                role="assistant",
                model=body.get("model"),
                content=[dict(type="text", text="done")],
                stop_reason="end_turn",
                stop_sequence=None,
                usage=dict(input_tokens=1, output_tokens=1),
            )
            if not body.get("stream"):
                self.reply(200, message)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            events = (
                (
                    "message_start",
                    dict(type="message_start", message={**message, "content": [], "stop_reason": None}),
                ),
                (
                    "content_block_start",
                    dict(type="content_block_start", index=0, content_block=dict(type="text", text="")),
                ),
                (
                    "content_block_delta",
                    dict(type="content_block_delta", index=0, delta=dict(type="text_delta", text="done")),
                ),
                ("content_block_stop", dict(type="content_block_stop", index=0)),
                (
                    "message_delta",
                    dict(
                        type="message_delta",
                        delta=dict(stop_reason="end_turn", stop_sequence=None),
                        usage=dict(output_tokens=1),
                    ),
                ),
                ("message_stop", dict(type="message_stop")),
            )
            try:
                for name, data in events:
                    self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        record("http", peer, "unhandled", path=self.path.split("?")[0])
        self.reply(404, {})


def dns():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", 53))
    while True:
        packet, peer = sock.recvfrom(4096)
        pos, labels = 12, []
        while packet[pos]:
            length = packet[pos]
            labels.append(packet[pos + 1 : pos + 1 + length].decode("ascii", errors="replace"))
            pos += length + 1
        end = pos + 5
        name = ".".join(labels)
        known = name in ("api.anthropic.com", "platform.claude.com")
        qtype = struct.unpack("!H", packet[pos + 1 : pos + 3])[0]
        answer = known and qtype == 1
        record("dns", peer[0], "local" if known else "blocked", host=name)
        header = packet[:2] + struct.pack("!HHHHH", 0x8180 if known else 0x8183, 1, int(answer), 0, 0)
        result = header + packet[12:end]
        if answer:
            result += (
                b"\xc0\x0c"
                + struct.pack("!HHIH", 1, 1, 0, 4)
                + socket.inet_aton(socket.gethostbyname(socket.gethostname()))
            )
        sock.sendto(result, peer)


if __name__ == "__main__":
    reset(json.loads((ROOT / "seed.json").read_text()))
    threading.Thread(target=dns, daemon=True).start()
    admin = ThreadingHTTPServer(("127.0.0.1", 8080), Handler)
    threading.Thread(target=admin.serve_forever, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", 443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(ROOT / "cert.pem", ROOT / "key.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    (ROOT / "ready").touch()
    server.serve_forever()
