import json

from aegisflow.evaluation.code_map_events import count_events


def test_counts_claude_and_codex_events_without_returning_inputs():
    def claude(identifier, name, arguments):
        return json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": identifier,
                            "name": "mcp__broker__" + name,
                            "input": arguments,
                        }
                    ]
                },
            }
        )

    def codex(identifier, name, arguments):
        return json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "mcp_tool_call", "id": identifier, "tool": name, "arguments": arguments},
            }
        )

    first = claude("one", "read_file", {"path": "src/example.py"})
    lines = [
        first,
        first,
        claude("two", "read_file", {"path": "src/example.py"}),
        codex("three", "code_map", {"kind": "callers", "name": "example"}),
        codex("four", "run_command", {"argv": ["rg", "private pattern"]}),
        "{",
    ]
    result = count_events(lines)
    assert (result.files_read, result.searches, result.code_map_calls, result.malformed) == (1, 1, 1, 1)
    assert "private" not in result.model_dump_json()
    assert "example" not in result.model_dump_json()
