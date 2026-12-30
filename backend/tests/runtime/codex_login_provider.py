"""Nhà cung cấp giả cho thí nghiệm Codex; chỉ lưu metadata."""

import base64
import json
import socket
import ssl
import struct
import threading
import time
from http.server import ThreadingHTTPServer

import claude_login_provider as base


def jwt(seconds=3600):
    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    return (
        part({"alg": "none"})
        + "."
        + part(
            {
                "exp": int(time.time()) + seconds,
                "https://api.openai.com/auth": {
                    "chatgpt_plan_type": "plus",
                    "chatgpt_account_id": "acct-fake",
                },
            }
        )
        + ".c2ln"
    )


class Handler(base.Handler):
    def reply(self, status, body):
        # Codex bỏ câu trả lời không có độ dài: TLS đóng không báo trước thì nó coi là bị cắt cụt.
        data = json.dumps(body).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or "{}")
        peer = self.client_address[0]
        path = self.path.split("?")[0]
        if path == "/reset" and peer == "127.0.0.1":
            base.reset(body)
            base.STATE["reject"] = body.get("reject", 0)
            self.reply(200, {})
            return
        base.record(
            "request", peer, host=self.headers.get("Host", "").split(":")[0], path=path, fields=sorted(body)
        )
        if path == "/oauth/token":
            with base.LOCK:
                base.STATE["calls"] += 1
                first = base.STATE["calls"] == 1
            base.record("refresh_enter", peer)
            (base.ROOT / "entered").touch()
            if first:
                base.hold("before")
                if (base.ROOT / "abort").exists():
                    base.record("refresh_abort", peer, "not_consumed")
                    (base.ROOT / "aborted").touch()
                    self.reply(503, {})
                    return
            with base.LOCK:
                token = body.get("refresh_token")
                valid = token == base.STATE["refresh"] and token not in base.STATE["used"]
                if valid:
                    base.STATE["used"].add(token)
                    base.STATE["refresh"] = base.invented("refresh")
                    base.STATE["access"] = jwt()
                    response = dict(
                        id_token=jwt(), access_token=base.STATE["access"], refresh_token=base.STATE["refresh"]
                    )
                else:
                    response = {"error": "invalid_grant"}
            base.record("refresh_consume", peer, "ok" if valid else "invalid_grant")
            (base.ROOT / "consumed").touch()
            if first:
                base.hold("after")
            self.reply(200 if valid else 400, response)
            base.record("refresh_reply", peer, "ok" if valid else "invalid_grant")
            return
        if path.endswith("/responses"):
            with base.LOCK:
                reject = base.STATE.get("reject", 0) > 0
                if reject:
                    base.STATE["reject"] -= 1
                valid = self.headers.get("Authorization") == "Bearer " + base.STATE["access"]
            base.record("model", peer, "unauthorized" if reject or not valid else "ok")
            (base.ROOT / "model").touch()
            if reject or not valid:
                self.reply(401, {"error": {"message": "expired", "type": "invalid_request_error"}})
                return
            output = {
                "type": "message",
                "id": "msg_fake",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "done", "annotations": []}],
            }
            message = {
                "id": "resp_fake",
                "object": "response",
                "created_at": 0,
                "status": "completed",
                "model": "fake",
                "output": [output],
                "usage": {"input_tokens": 32, "output_tokens": 16, "total_tokens": 48},
            }
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                for event, data in (
                    (
                        "response.created",
                        {"response": {**message, "status": "in_progress", "output": [], "usage": None}},
                    ),
                    (
                        "response.output_item.added",
                        {"output_index": 0, "item": {**output, "status": "in_progress"}},
                    ),
                    ("response.output_item.done", {"output_index": 0, "item": output}),
                    ("response.completed", {"response": message}),
                ):
                    self.wfile.write(
                        f"event: {event}\ndata: {json.dumps({'type': event, **data})}\n\n".encode()
                    )
                    self.wfile.flush()
            except OSError:
                pass
            return
        self.reply(404, {})


class TLSServer(ThreadingHTTPServer):
    def get_request(self):
        while True:
            try:
                return super().get_request()
            except ssl.SSLError as error:
                base.record("tls_error", outcome=error.reason)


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
        name = ".".join(labels)
        known = name in ("chatgpt.com", "auth.openai.com")
        answer = known and struct.unpack("!H", packet[pos + 1 : pos + 3])[0] == 1
        base.record("dns", peer[0], "local" if known else "blocked", host=name)
        result = (
            packet[:2]
            + struct.pack("!HHHHH", 0x8180 if known else 0x8183, 1, int(answer), 0, 0)
            + packet[12 : pos + 5]
        )
        if answer:
            result += (
                b"\xc0\x0c"
                + struct.pack("!HHIH", 1, 1, 0, 4)
                + socket.inet_aton(socket.gethostbyname(socket.gethostname()))
            )
        sock.sendto(result, peer)


if __name__ == "__main__":
    base.reset(json.loads((base.ROOT / "seed.json").read_text()))
    threading.Thread(target=dns, daemon=True).start()
    admin = ThreadingHTTPServer(("127.0.0.1", 8080), Handler)
    threading.Thread(target=admin.serve_forever, daemon=True).start()
    server = TLSServer(("0.0.0.0", 443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(base.ROOT / "cert.pem", base.ROOT / "key.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    (base.ROOT / "ready").touch()
    server.serve_forever()
