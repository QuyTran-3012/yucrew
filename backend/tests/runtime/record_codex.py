"""Ghi stdout Codex với Responses API giả, không dùng tài khoản thật."""

import json
import os
import re
import signal
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast


class Server(ThreadingHTTPServer):
    daemon_threads = True
    case: str
    calls = 0
    second = threading.Event()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_CONNECT(self):
        self.send_error(403)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        server = cast(Server, self.server)

        case = server.case
        if case.startswith("http-"):
            status = int(case.split("-")[1])
            body = (
                {
                    "error": {
                        "message": "exhausted",
                        "type": "insufficient_quota",
                        "code": "insufficient_quota",
                    }
                }
                if case.endswith("quota")
                else {"error": {"message": "fake failure"}}
            )
            if case.endswith("usage"):
                body = {"error": {"type": "usage_limit_reached", "resets_at": 1893456000}}
            data = b"<html>\n<b>x</b>\n</html>" if case.endswith("html") else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            # Máy chủ thật luôn kèm hai header này và CLI nối chúng vào thông báo lỗi.
            self.send_header("x-request-id", "req_abc123")
            self.send_header("cf-ray", "ray1-SIN")
            self.end_headers()
            self.wfile.write(data)
            return
        server.calls += 1
        turn = server.calls
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        response = {
            "id": f"response-{turn}",
            "object": "response",
            "created_at": 0,
            "status": "completed",
            "model": "fake",
            "output": [],
            "usage": {
                "input_tokens": 101 if turn == 1 else 211,
                "output_tokens": 37 if turn == 1 else 47,
                "input_tokens_details": {"cached_tokens": 23 if turn == 1 else 43},
                "output_tokens_details": {"reasoning_tokens": 11 if turn == 1 else 13},
                "total_tokens": 138 if turn == 1 else 258,
            },
        }
        item = (
            {
                "type": "function_call",
                "id": "item-1",
                "call_id": "call-1",
                "name": "exec_command",
                "arguments": '{"cmd":"printf ok"}',
                "status": "completed",
            }
            if turn == 1
            else {
                "type": "message",
                "id": "item-2",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "done", "annotations": []}],
            }
        )
        response["output"] = [item]
        events = [
            (
                "response.created",
                {
                    "type": "response.created",
                    "response": {**response, "status": "in_progress", "output": [], "usage": None},
                },
            ),
            (
                "response.output_item.added",
                {
                    "type": "response.output_item.added",
                    "output_index": 0,
                    "item": {**item, "status": "in_progress"},
                },
            ),
            (
                "response.output_item.done",
                {"type": "response.output_item.done", "output_index": 0, "item": item},
            ),
            ("response.completed", {"type": "response.completed", "response": response}),
        ]
        try:
            for name, data in events:
                self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())
                self.wfile.flush()
                if case == "broken" or (case == "sigint" and turn == 2):
                    server.second.set()
                    if case == "sigint":
                        threading.Event().wait(15)
                    break
        except (BrokenPipeError, ConnectionResetError):
            pass


class Proxy(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_CONNECT(self):
        self.send_error(403)

    def do_POST(self):
        self.send_error(403)

    def do_GET(self):
        self.send_error(403)


def record(case: str, destination: Path) -> None:
    server = Server(("127.0.0.1", 0), Handler)
    server.case = case
    server.calls = 0
    server.second = threading.Event()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    proxy = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    proxy_thread.start()
    try:
        with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
            home = Path(temporary)
            (home / "codex").mkdir()
            url = f"http://127.0.0.1:{server.server_port}"
            proxy_url = f"http://127.0.0.1:{proxy.server_port}"
            env = {
                "PATH": os.environ["PATH"],
                "HOME": str(home),
                "CODEX_HOME": str(home / "codex"),
                "FAKE_MODEL_KEY": "fake-" + "key",
                "HTTP_PROXY": proxy_url,
                "HTTPS_PROXY": proxy_url,
                "ALL_PROXY": proxy_url,
                "http_proxy": proxy_url,
                "https_proxy": proxy_url,
                "all_proxy": proxy_url,
                "NO_PROXY": "127.0.0.1",
            }
            config = {
                "model": "fake",
                "model_provider": "fake",
                "model_providers.fake.name": "fake",
                "model_providers.fake.base_url": url + "/v1",
                "model_providers.fake.env_key": "FAKE_MODEL_KEY",
                "model_providers.fake.wire_api": "responses",
                "model_providers.fake.supports_websockets": False,
                "model_providers.fake.request_max_retries": 0,
                "model_providers.fake.stream_max_retries": 0,
                "analytics.enabled": False,
                "feedback.enabled": False,
                "check_for_update_on_startup": False,
                "project_doc_max_bytes": 0,
            }
            args = [
                "codex",
                "exec",
                "--json",
                "--ignore-user-config",
                "--ignore-rules",
                "--skip-git-repo-check",
                "--ephemeral",
                "--sandbox",
                "read-only",
            ]
            for key, value in config.items():
                args += ["-c", key + "=" + json.dumps(value)]
            args += ["--", "Run the requested tool and finish."]
            process = subprocess.Popen(
                args,
                cwd=home,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            if case == "sigint" and server.second.wait(15):
                os.killpg(process.pid, signal.SIGINT)
            try:
                output, _ = process.communicate(timeout=25)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                output, _ = process.communicate(timeout=5)
            # Chỉ giữ trường cần kiểm thử; không giữ đường dẫn hay định danh thật.
            lines = []
            for line in output.splitlines():
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    if "thread_id" in event:
                        event["thread_id"] = "thread"
                    item = event.get("item")
                    if isinstance(item, dict) and item.get("type") == "command_execution":
                        item["command"] = "<command>"
                        if "aggregated_output" in item:
                            item["aggregated_output"] = "<output>"
                    clean = json.dumps(event, ensure_ascii=True).replace(str(home), "<home>")
                    clean = re.sub(r"http://127\.0\.0\.1:\d+", "http://model.invalid", clean)
                    lines.append(clean)
            destination.write_text("\n".join(lines) + ("\n" if lines else ""))
    finally:
        proxy.shutdown()
        proxy.server_close()
        proxy_thread.join(timeout=3)
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


if __name__ == "__main__":
    directory = Path(__file__).parents[1] / "fixtures" / "usage"
    for name in (
        "ok",
        "sigint",
        "broken",
        "http-401",
        "http-401-html",
        "http-403",
        "http-403-html",
        "http-429",
        "http-429-quota",
        "http-429-usage",
        "http-500",
    ):
        record(name, directory / f"codex-0.171.0-{name}.jsonl")
