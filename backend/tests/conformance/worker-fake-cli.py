#!/usr/bin/env python3
"""CLI giả: gọi model giả và thi hành đúng công cụ MCP mà model yêu cầu."""

import json
import os
import sys
import urllib.request
from pathlib import Path


def post(url, body, headers):
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(
        url,
        json.dumps(body).encode(),
        {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **headers,
        },
    )
    with client.open(request, timeout=180) as response:
        return json.load(response)


def main():
    if "--version" in sys.argv:
        print("2.1.332 (Claude Code)")
        return
    server = json.loads(Path("/run/aegis/mcp.json").read_text())["mcpServers"]["broker"]
    serial = 0

    def rpc(method, params):
        nonlocal serial
        serial += 1
        result = post(
            server["url"],
            {
                "jsonrpc": "2.0",
                "id": serial,
                "method": method,
                "params": params,
            },
            {**server["headers"], "MCP-Protocol-Version": "2025-03-26"},
        )
        assert "error" not in result
        return result["result"]

    rpc(
        "initialize",
        {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "fake-cli", "version": "1"},
        },
    )
    tools = rpc("tools/list", {})["tools"]
    names = ["mcp__broker__" + tool["name"] for tool in tools]
    print(json.dumps({"type": "system", "subtype": "init", "tools": names}), flush=True)
    messages = [{"role": "user", "content": sys.stdin.read()}]
    for turn in range(20):
        response = post(
            os.environ["ANTHROPIC_BASE_URL"].rstrip("/") + "/v1/messages",
            {
                "model": sys.argv[sys.argv.index("--model") + 1],
                "messages": messages,
                "tools": [{"name": name} for name in names],
            },
            {},
        )
        response["usage"].update(cache_read_input_tokens=0, cache_creation_input_tokens=0)
        print(json.dumps({"type": "assistant", "message": response}), flush=True)
        messages.append({"role": "assistant", "content": response["content"]})
        calls = [part for part in response["content"] if part["type"] == "tool_use"]
        if not calls:
            print(
                json.dumps(
                    {
                        "type": "result",
                        "subtype": "success",
                        "is_error": False,
                        "usage": {
                            "input_tokens": 32 * (turn + 1),
                            "output_tokens": 16 * (turn + 1),
                            "cache_read_input_tokens": 0,
                            "cache_creation_input_tokens": 0,
                        },
                    }
                ),
                flush=True,
            )
            return
        results = []
        for call in calls:
            result = rpc(
                "tools/call", {"name": call["name"].removeprefix("mcp__broker__"), "arguments": call["input"]}
            )
            assert not result.get("isError"), "fake_tool_failed"
            results.append({"type": "tool_result", "tool_use_id": call["id"], "content": json.dumps(result)})
        messages.append({"role": "user", "content": results})
    raise RuntimeError("fake_turn_limit")


if __name__ == "__main__":
    main()
