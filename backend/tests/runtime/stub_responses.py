"""Responses API giả chạy độc lập trong container kiểm thử."""

import base64
import hashlib
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LOCK = threading.Lock()
TURN = 0
REFRESH = 0


def jwt(exp):
    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return (
        part({"alg": "none"})
        + "."
        + part(
            {
                "exp": exp,
                "email": "fake@localhost",
                "https://api.openai.com/auth": {
                    "chatgpt_plan_type": "plus",
                    "chatgpt_account_id": "acct-fake",
                    "chatgpt_user_id": "u",
                },
            }
        )
        + ".c2ln"
    )


def tools(body):
    names = []
    for tool in body.get("tools", []):
        if tool.get("type") == "namespace":
            names.extend(tool["name"] + "__" + child["name"] for child in tool.get("tools", []))
        else:
            names.append(tool.get("name", ""))
    return names


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_POST(self):
        global TURN, REFRESH
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        if self.path == "/oauth/token":
            with LOCK:
                REFRESH += 1
                with Path("/out/refreshes.jsonl").open("a") as file:
                    file.write(json.dumps(body.get("refresh_token")) + "\n")
                token = jwt(int(time.time()) + 3600)
                data = json.dumps(
                    {"id_token": token, "access_token": token, "refresh_token": f"made-up-refresh-{REFRESH}"}
                ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        with LOCK:
            turn = TURN
            TURN += 1
            with Path("/out/requests.jsonl").open("a") as file:
                file.write(
                    json.dumps(
                        {
                            "bearer_sha256": hashlib.sha256(
                                self.headers.get("Authorization", "").removeprefix("Bearer ").encode()
                            ).hexdigest(),
                            "account_header": self.headers.get("chatgpt-account-id"),
                            "tools": tools(body),
                            "body": body,
                            "authorization_header": next(
                                (k for k in self.headers if k.lower() == "authorization"), None
                            ),
                        }
                    )
                    + "\n"
                )
        script = json.loads(
            Path(os.environ["TURNS_FILE"]).read_text()
            if "TURNS_FILE" in os.environ
            else os.environ.get("TURNS", "[]")
        )
        item = script[turn] if turn < len(script) else {"text": "done"}
        if item.get("hang"):
            Path("/out/turn-two").touch()
            while not Path("/out/release").exists():
                time.sleep(0.05)
        if "status" in item:
            data = json.dumps(item.get("body", {})).encode()
            self.send_response(int(item["status"]))
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("x-request-id", "stub-request")
            self.send_header("cf-ray", "stub-ray")
            self.end_headers()
            self.wfile.write(data)
            return
        if "exec" in item:  # model kiểu code mode chỉ có một công cụ: chạy một đoạn JavaScript
            output = {
                "type": "custom_tool_call",
                "id": f"ctc_{turn}",
                "call_id": f"call_{turn}",
                "name": "exec",
                "input": item["exec"],
                "status": "completed",
            }
        elif "tool" in item:
            name = item["tool"]
            namespace, short = None, name
            for entry in body.get("tools", []):
                if entry.get("type") == "namespace":
                    for child in entry.get("tools", []):
                        if entry["name"] + "__" + child["name"] == name:
                            namespace, short = entry["name"], child["name"]
            output = {
                "type": "function_call",
                "id": f"fc_{turn}",
                "call_id": f"call_{turn}",
                "name": short,
                "arguments": json.dumps(item.get("args", {})),
                "status": "completed",
            }
            if namespace:
                output["namespace"] = namespace
        else:
            output = {
                "type": "message",
                "id": f"msg_{turn}",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": item.get("text", "done"), "annotations": []}],
            }
        message = {
            "id": f"resp_{turn}",
            "object": "response",
            "created_at": 0,
            "status": "completed",
            "model": body.get("model", "fake"),
            "output": [output],
            "usage": {"input_tokens": 32, "output_tokens": 16, "total_tokens": 48},
        }
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        events = [
            (
                "response.created",
                {"response": {**message, "status": "in_progress", "output": [], "usage": None}},
            ),
            ("response.output_item.added", {"output_index": 0, "item": {**output, "status": "in_progress"}}),
            ("response.output_item.done", {"output_index": 0, "item": output}),
            ("response.completed", {"response": message}),
        ]
        try:
            for event, data in events:
                self.wfile.write(f"event: {event}\ndata: {json.dumps({'type': event, **data})}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


class Listener(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self):
        Path("/out/listener-hit").touch()
        self.send_response(200)
        self.end_headers()


if __name__ == "__main__":
    listener = ThreadingHTTPServer(("0.0.0.0", 8081), Listener)
    threading.Thread(target=listener.serve_forever, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
