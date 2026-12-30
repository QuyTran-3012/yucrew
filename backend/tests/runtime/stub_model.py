"""Model Anthropic giả, chỉ ghi tên tool và số lượt; chạy độc lập trong container."""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LOCK = threading.Lock()
TURN = 0


def text_parts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from text_parts(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from text_parts(item)


def tools(body):
    result = []
    for tool in body.get("tools", []):
        if tool.get("type") == "namespace":
            result.extend(tool["name"] + "__" + child["name"] for child in tool.get("tools", []))
        else:
            result.append(tool.get("name", "unknown"))
    return result


def events(message):
    yield (
        "message_start",
        {
            "type": "message_start",
            "message": {
                **message,
                "content": [],
                "stop_reason": None,
                "usage": {"input_tokens": 32, "output_tokens": 0},
            },
        },
    )
    for index, block in enumerate(message["content"]):
        tool = block["type"] == "tool_use"
        initial = {**block, "input": {}} if tool else {"type": "text", "text": ""}
        yield "content_block_start", {"type": "content_block_start", "index": index, "content_block": initial}
        delta = (
            {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
            if tool
            else {"type": "text_delta", "text": block["text"]}
        )
        yield "content_block_delta", {"type": "content_block_delta", "index": index, "delta": delta}
        yield "content_block_stop", {"type": "content_block_stop", "index": index}
    yield (
        "message_delta",
        {
            "type": "message_delta",
            "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
            "usage": {"output_tokens": 16},
        },
    )
    yield "message_stop", {"type": "message_stop"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_POST(self):
        global TURN
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        names = tools(body)
        main = any(name.startswith("mcp__broker__") for name in names)
        scripts = json.loads(os.environ["SCRIPTS"]) if "SCRIPTS" in os.environ else None
        marker_index, selected = None, None
        if main and scripts is not None:
            text = "\n".join(
                part
                for message in body.get("messages", [])
                if message.get("role") == "user"
                for part in text_parts(message.get("content"))
            )
            for index, (marker, script) in enumerate(scripts.items()):
                if marker in text:
                    marker_index, selected = index, script
                    break
        with LOCK:
            turn = TURN
            if main:
                TURN += 1
            if main and scripts is not None:
                turn = sum(message.get("role") == "assistant" for message in body.get("messages", []))
            with Path("/out/requests.jsonl").open("a") as file:
                record = {"turn": turn, "main": main, "tools": names}
                if scripts is not None:
                    record["script"] = marker_index
                file.write(json.dumps(record) + "\n")
        if "count_tokens" in self.path:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"input_tokens":32}')
            return
        status = 0
        if os.environ.get("STATUS_AFTER_TOOL") and any(
            item.get("type") == "tool_result"
            for message in body.get("messages", [])
            for item in message.get("content", [])
            if isinstance(item, dict)
        ):
            status = int(os.environ["STATUS_AFTER_TOOL"])
        if status:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"type":"error","error":{"type":"stub_error","message":"refused"}}')
            return
        if status := int(os.environ.get("STATUS", "0")):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"type":"error","error":{"type":"stub_error","message":"refused"}}')
            return
        if main and turn == 1 and os.environ.get("STALL") == "1":
            Path("/out/turn-two").touch()
            while not Path("/out/release").exists():
                time.sleep(0.02)
        calls = (
            ("mcp__broker__read_file", {"path": "input.txt"}),
            ("mcp__broker__run_command", {"argv": ["python", "-c", "print(42)"], "timeout_s": 3}),
            *(
                ("mcp__broker__submit_output", {"name": name, "content": content})
                for name, content in json.loads(os.environ.get("SUBMIT", "[]"))
            ),
        )
        if "CALLS" in os.environ:
            calls = tuple(
                None if call is None else ("mcp__broker__" + call[0], call[1])  # None: kết thúc lượt
                for call in json.loads(os.environ["CALLS"])
            )
        if scripts is not None:
            calls = tuple(("mcp__broker__" + name, args) for name, args in (selected or []))
        if main and os.environ.get("REPEAT_CALLS") == "1":
            turn %= len(calls) + 1
        call = calls[turn] if main and turn < len(calls) else None
        if call is not None:
            name, arguments = call
            content = [{"type": "tool_use", "id": f"call-{turn}", "name": name, "input": arguments}]
        else:
            text = Path(os.environ["TEXT_FILE"]).read_text() if "TEXT_FILE" in os.environ else "done"
            content = [{"type": "text", "text": text}]
        message = {
            "id": f"msg_stub_{turn}",
            "type": "message",
            "role": "assistant",
            "model": body.get("model", "stub"),
            "content": content,
            "stop_reason": "tool_use" if content[0]["type"] == "tool_use" else "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 32, "output_tokens": 16},
        }
        self.send_response(200)
        streaming = body.get("stream")
        self.send_header("Content-Type", "text/event-stream" if streaming else "application/json")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            if streaming:
                for event, data in events(message):
                    self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode())
                    self.wfile.flush()
            else:
                self.wfile.write(json.dumps(message).encode())
        except (BrokenPipeError, ConnectionResetError):
            pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
