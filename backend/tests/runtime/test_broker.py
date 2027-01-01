import os
import socket
import stat
import threading
from contextlib import contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import pytest

from aegisflow.contracts.execution import CommandBinding
from aegisflow.runtime.binding import BoundCommand
from aegisflow.runtime.output import ToolOutput


class CountingSandbox:
    def __init__(self, output: ToolOutput | None = None):
        self.calls = 0
        self.envs: list[object] = []
        self.output = output or ToolOutput(3, "x" * 200000 + "FAILED test_x", "", False, False)

    def run(self, argv, timeout_s, cwd="/workspace", env=None):
        self.calls += 1
        self.envs.append(env)
        return self.output

    def read_file(self, path):
        return ToolOutput(0, "ok", "", False, False)

    def write_file(self, path, content):
        return ToolOutput(0, "ok", "", False, False)


@contextmanager
def running(
    sandbox=None,
    *,
    commands=None,
    rebind=None,
    allow_write=False,
    epoch=None,
    on_receipt=None,
    socket_path=None,
    store_raw=None,
    outputs=None,
    on_activity=None,
    code_map=None,
    code_map_stop=lambda: False,
):
    from aegisflow.runtime.broker import Broker, BrokerScope

    sandbox = sandbox or CountingSandbox()
    receipts = []
    epoch = epoch or [1]
    directory_context = (
        TemporaryDirectory() if socket_path is None else nullcontext(str(Path(socket_path).parent))
    )
    with directory_context as directory:
        broker = Broker(
            sandbox,
            socket_path=socket_path or str(Path(directory) / "broker.sock"),
            scope=BrokerScope("a", 1, 1),
            allow_write=allow_write,
            commands=commands,
            rebind=rebind or (lambda _: pytest.fail("unexpected rebind")),
            epoch_now=lambda: epoch[0],
            on_receipt=on_receipt or (lambda receipt, raw: receipts.append((receipt, raw))),
            store_raw=store_raw,
            outputs=outputs,
            on_activity=on_activity,
            code_map=code_map,
            code_map_stop=code_map_stop,
        )
        with (
            broker,
            httpx.Client(
                transport=httpx.HTTPTransport(uds=broker.socket_path), base_url="http://localhost:8000"
            ) as client,
        ):
            client.headers.update(
                {
                    "Authorization": f"Bearer {broker.token}",
                    "Accept": "application/json, text/event-stream",
                }
            )
            yield broker, client, sandbox, receipts, epoch


def call(client, name, arguments):
    return client.post(
        "/mcp",
        headers={
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    ).json()


def bound(env=None):
    binding = CommandBinding(
        argv=("/workspace/tool",),
        executable_digest="a" * 64,
        cwd="/workspace",
        env_profile="default",
        image_digest="b" * 64,
        policy_epoch=1,
    )
    return BoundCommand(command_id="cmd", binding=binding, env=env or {})


def test_auth_tools_and_empty_mcp_surfaces():
    with running(allow_write=True) as (broker, client, *_):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        authorization = client.headers.pop("Authorization")
        assert client.post("/mcp", json=request).status_code == 401
        client.headers["Authorization"] = authorization
        headers = {
            "Authorization": f"Bearer {broker.token}",
            "Accept": "application/json, text/event-stream",
        }
        tools = client.post("/mcp", json=request, headers=headers).json()["result"]["tools"]
        assert {tool["name"] for tool in tools} == {"read_file", "write_file", "run_command"}
        for method, key in (
            ("resources/list", "resources"),
            ("resources/templates/list", "resourceTemplates"),
            ("prompts/list", "prompts"),
        ):
            response = client.post("/mcp", headers=headers, json={**request, "method": method}).json()
            assert "error" in response or response["result"][key] == []
        assert broker.offered_tools == tuple(sorted("mcp__broker__" + tool["name"] for tool in tools))


def test_invalid_arguments_and_unknown_tool_make_one_receipt_without_running():
    bad = [
        ("run_command", {}),
        ("run_command", {"argv": [1], "timeout_s": 1}),
        ("run_command", {"argv": ["x"], "timeout_s": 1, "extra": "canary"}),
        ("missing_tool", {"value": "canary"}),
    ]
    for name, arguments in bad:
        with running() as (_, client, sandbox, receipts, _):
            response = call(client, name, arguments)
            assert response["result"]["isError"]
            assert sandbox.calls == 0
            assert len(receipts) == 1
            assert receipts[0][0].error_code in {"invalid_arguments", "unknown_tool"}
            assert "canary" not in str(receipts[0])


def test_command_output_receipt_and_timeout():
    with running() as (_, client, sandbox, receipts, _):
        response = call(client, "run_command", {"argv": ["test"], "timeout_s": 10})
        assert "FAILED test_x" in str(response) and "200000" not in str(response)
        assert receipts[0][0].exit_code == receipts[0][0].projection.exit_code == 3
        assert receipts[0][1] == (sandbox.output.stdout + sandbox.output.stderr).encode()
    timed = CountingSandbox(ToolOutput(None, "partial", "", True, False))
    with running(timed) as (_, client, _, receipts, _):
        response = call(client, "run_command", {"argv": ["test"], "timeout_s": 1})
        assert not response["result"].get("isError", False)
        assert receipts[0][0].exit_code is None and receipts[0][0].error_code == "timed_out"


def test_invalid_command_and_epoch_refusal():
    with running() as (broker, client, sandbox, receipts, _):
        for args in (
            {"argv": [], "timeout_s": 1},
            {"argv": ["x\x00y"], "timeout_s": 1},
            {"argv": ["x"], "timeout_s": True},
        ):
            assert call(client, "run_command", args)["result"]["isError"]
        broker.revoke()
        assert call(client, "run_command", {"argv": ["x"], "timeout_s": 1})["result"]["isError"]
        assert sandbox.calls == 0 and len(receipts) == 4
    with running() as (_, client, _, receipts, epoch):
        assert not call(client, "read_file", {"path": "a"})["result"].get("isError", False)
        epoch[0] = 2
        assert call(client, "read_file", {"path": "a"})["result"]["isError"]
        assert receipts[-1][0].error_code == "revoked"


def test_binding_and_environment_changes_refuse_without_running():
    approved = bound({"KEEP": "yes"})
    changed = [approved]
    sandbox = CountingSandbox()
    with running(sandbox, commands={"cmd": approved}, rebind=lambda _: changed[0]) as (
        _,
        client,
        _,
        receipts,
        _,
    ):
        assert call(client, "run_command", {"argv": ["other"], "timeout_s": 1})["result"]["isError"]
        for field, value in (
            ("image_digest", "c" * 64),
            ("executable_digest", "d" * 64),
            ("policy_epoch", 2),
        ):
            changed[0] = approved.model_copy(
                update={"binding": approved.binding.model_copy(update={field: value})}
            )
            assert call(client, "run_command", {"argv": ["/workspace/tool"], "timeout_s": 1})["result"][
                "isError"
            ]
        changed[0] = approved.model_copy(update={"env": {"KEEP": "no"}})
        assert call(client, "run_command", {"argv": ["/workspace/tool"], "timeout_s": 1})["result"]["isError"]
        assert sandbox.calls == 0 and len(receipts) == 5
    with running(CountingSandbox(), commands={"cmd": approved}, rebind=lambda _: approved) as (
        _,
        client,
        sandbox,
        _,
        _,
    ):
        assert not call(client, "run_command", {"argv": ["/workspace/tool"], "timeout_s": 1})["result"].get(
            "isError", False
        )
        assert sandbox.envs == [{"KEEP": "yes"}]


def test_receipt_and_sandbox_exceptions_are_not_disclosed():
    canary = "sensitive" + "-exception-" + "canary"

    class Broken(CountingSandbox):
        def read_file(self, path):
            raise RuntimeError(canary)

    with running(Broken()) as (_, client, _, receipts, _):
        response = call(client, "read_file", {"path": "a"})
        assert response["result"]["isError"] and canary not in str(response)
        assert canary not in str(receipts) and receipts[0][0].error_code == "tool_failed"

    def raising(receipt, raw):
        raise RuntimeError(canary)

    with running(on_receipt=raising) as (_, client, _, _, _):
        response = call(client, "read_file", {"path": "a"})
        assert (
            response["result"]["isError"]
            and "receipt_failed" in str(response)
            and canary not in str(response)
        )
        assert "receipt_failed" in str(call(client, "missing_tool", {}))


def test_large_stream_is_bounded_but_keeps_heads_and_tails():
    output = ToolOutput(
        0,
        "HEAD-OUT" + "o" * (5 * 1024 * 1024) + "TAIL-OUT",
        "HEAD-ERR" + "e" * (5 * 1024 * 1024) + "TAIL-ERR",
        False,
        False,
    )
    with running(CountingSandbox(output)) as (_, client, _, _, _):
        text = call(client, "run_command", {"argv": ["x"], "timeout_s": 1})["result"]["content"][0]["text"]
        assert len(text) < 70 * 1024
        assert all(value in text for value in ("HEAD-OUT", "TAIL-OUT", "HEAD-ERR", "TAIL-ERR"))


def test_socket_lifecycle_and_stale_socket(tmp_path):
    path = tmp_path / "broker.sock"
    with socket.socket(socket.AF_UNIX) as stale:
        stale.bind(str(path))
    with running(socket_path=str(path)) as (_, *_):
        assert stat.S_IMODE(os.stat(tmp_path).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert not path.exists()
    path.write_text("occupied")
    with pytest.raises(ValueError), running(socket_path=str(path)):
        pass
    path.unlink()
    with pytest.raises(ValueError), running(socket_path=str(tmp_path / ("a" * 101))):
        pass


def test_wrong_foreign_and_repeated_tokens_are_refused():
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    with running() as (first, client, *_), running() as (second, *_):
        client.headers.pop("Authorization")
        own = ("Authorization", f"Bearer {first.token}")
        for headers in (
            [("Authorization", "Bearer wrong")],
            [("Authorization", f"Bearer {second.token}")],
            [own, own],
        ):
            assert client.post("/mcp", json=request, headers=headers).status_code == 401
        assert client.post("/mcp", json=request, headers=[own]).status_code == 200


def test_active_socket_is_not_replaced(tmp_path):
    path = str(tmp_path / "broker.sock")
    with running(socket_path=path) as (_, client, *_):
        with pytest.raises(ValueError, match="socket_in_use"), running(socket_path=path):
            pass
        assert not call(client, "read_file", {"path": "a"})["result"].get("isError", False)


def test_revoke_during_running_call():
    entered, release = threading.Event(), threading.Event()

    class Waiting(CountingSandbox):
        def run(self, argv, timeout_s, cwd="/workspace", env=None):
            entered.set()
            assert release.wait(5)
            return super().run(argv, timeout_s, cwd, env)

    with running(Waiting()) as (broker, client, sandbox, receipts, _):
        arguments = {"argv": ["x"], "timeout_s": 1}
        result = []
        thread = threading.Thread(target=lambda: result.append(call(client, "run_command", arguments)))
        thread.start()
        assert entered.wait(5)
        broker.revoke()
        release.set()
        thread.join(5)
        assert result[0]["result"]["isError"]
        assert call(client, "run_command", arguments)["result"]["isError"]
        assert sandbox.calls == 1
        assert [receipt.error_code for receipt, _ in receipts] == ["revoked", "revoked"]


def test_store_full_output_and_stable_projection_and_refusal():
    saved = []
    output = ToolOutput(0, "out" * 10000, "err" * 10000, False, False)
    with running(CountingSandbox(output), store_raw=lambda raw: saved.append(raw) or "d" * 64) as (
        _,
        client,
        _,
        receipts,
        _,
    ):
        for _ in range(2):
            response = call(client, "run_command", {"argv": ["x"], "timeout_s": 1})
            assert not response["result"].get("isError", False)
            assert "omitted" in str(response)
        assert saved == [(output.stdout + output.stderr).encode()] * 2
        assert receipts[0][0].raw_ref == "d" * 64
        assert receipts[0][0].projection_ref == receipts[1][0].projection_ref
        assert all(getattr(receipts[0][0], name) is None for name in ("executed", "passed", "failed"))
        call(client, "run_command", {"argv": [], "timeout_s": 1})
        assert len(saved) == 2
        call(client, "read_file", {"path": "file"})
        assert saved[-1] == b"ok"


def test_store_failure_prevents_receipt():
    def fail(raw):
        raise RuntimeError("failure")

    with running(store_raw=fail) as (_, client, _, receipts, _):
        response = call(client, "read_file", {"path": "file"})
        assert response["result"]["isError"]
        assert "receipt_failed" in str(response)
        assert not receipts


def test_masked_storage_catches_secret_across_streams():
    from aegisflow.context.projection import store_masked

    secret = b"sk-" + b"a" * 24
    output = ToolOutput(0, secret[:10].decode(), secret[10:].decode(), False, False)
    saved = []
    with running(
        CountingSandbox(output), store_raw=store_masked(lambda raw: saved.append(raw) or "a" * 64)
    ) as (_, client, _, _, _):
        response = call(client, "run_command", {"argv": ["x"], "timeout_s": 1})
        assert not response["result"].get("isError", False)
        assert saved == [b"[line withheld]"]


def test_submit_tool_and_sanitized_rejection():
    import json

    from aegisflow.runtime.submit import OutputBox

    box = OutputBox(frozenset({"requirements"}))
    with running(outputs=box) as (broker, client, _, receipts, _):
        tools = client.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        ).json()["result"]["tools"]
        tool = next(t for t in tools if t["name"] == "submit_output")
        assert "requirements" in tool["description"]
        assert "mcp__broker__submit_output" in broker.offered_tools
        secret = "secret" + "-example"
        result = call(client, "submit_output", {"name": secret, "content": "x"})["result"]
        assert result["isError"] and secret not in str(result)
        assert json.loads(result["content"][0]["text"])["problems"][0]["code"] == "unknown_output"
        assert receipts[-1][0].error_code == "output_rejected" and receipts[-1][1] is None
        result = call(client, "submit_output", {"name": "requirements", "content": "ok"})["result"]
        assert not result.get("isError", False)
        assert result["structuredContent"] == {"accepted": "requirements", "missing": []}
        broker.revoke()
        assert call(client, "submit_output", {"name": "requirements", "content": "later"})["result"][
            "isError"
        ]
        assert box.drafts() == {"requirements": "ok"}


def test_invalid_path_is_reported():
    class BadPath(CountingSandbox):
        def read_file(self, path):
            raise ValueError("invalid_path")

    with running(BadPath()) as (_, client, _, receipts, _):
        result = call(client, "read_file", {"path": "x"})["result"]
        assert result["isError"] and "invalid_path" in str(result)
        assert receipts[-1][0].error_code == "invalid_path"


def test_revocation_during_submission_does_not_keep_draft(monkeypatch):
    from aegisflow.runtime import submit as module

    box = module.OutputBox(frozenset({"requirements"}))
    entered, release = threading.Event(), threading.Event()
    original = module.check_draft

    def slow(kind, content):
        entered.set()
        assert release.wait(5)
        return original(kind, content)

    monkeypatch.setattr(module, "check_draft", slow)
    with running(outputs=box) as (broker, client, _, _, _):
        response = []
        thread = threading.Thread(
            target=lambda: response.append(
                call(client, "submit_output", {"name": "requirements", "content": "ok"})
            )
        )
        thread.start()
        assert entered.wait(5)
        broker.revoke()
        release.set()
        thread.join(5)
        assert not thread.is_alive()
        assert response[0]["result"]["isError"]
        assert box.missing() == ("requirements",)


def test_epoch_change_during_submission_does_not_keep_draft(monkeypatch):
    from aegisflow.runtime import submit as module

    box = module.OutputBox(frozenset({"requirements"}))
    epoch = [1]
    original = module.check_draft

    def slow(kind, content):
        epoch[0] = 2
        return original(kind, content)

    monkeypatch.setattr(module, "check_draft", slow)
    with running(outputs=box, epoch=epoch) as (_, client, _, _, _):
        assert call(client, "submit_output", {"name": "requirements", "content": "ok"})["result"]["isError"]
        assert box.missing() == ("requirements",)


def test_resources_are_empty_and_reads_refused():
    with running() as (_, client, sandbox, receipts, _):
        for method, key in (
            ("resources/list", "resources"),
            ("resources/templates/list", "resourceTemplates"),
        ):
            result = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method}).json()
            assert result["result"][key] == []
        for uri in ("file:///run/secret/token", "/proc/self/environ", "../", "http://127.0.0.1:1/"):
            result = client.post(
                "/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": uri}}
            ).json()
            assert "error" in result
            assert uri not in str(result)
        assert sandbox.calls == 0
        assert not receipts


def test_package_rejection_tells_agent_how_to_fix():
    import json

    from aegisflow.context.outputs import OutputRejected, Problem
    from aegisflow.runtime.submit import OutputBox

    def refuse(name, draft):
        raise OutputRejected((Problem("local in package.json", "package_undeclared"),))

    with running(outputs=OutputBox(frozenset({"requirements"}), refuse)) as (_, client, _, _, _):
        result = call(client, "submit_output", {"name": "requirements", "content": "ok"})["result"]
        problem = json.loads(result["content"][0]["text"])["problems"][0]
        assert problem["code"] == "package_undeclared"
        assert "remove" in problem["message"].lower()
        assert "approved" in problem["message"].lower()


@pytest.mark.parametrize(
    "code",
    [
        "package_undeclared",
        "manifest_invalid",
        "manifest_limit",
        "package_known",
        "package_existing",
        "package_duplicate",
    ],
)
def test_each_package_problem_has_plain_agent_message(code):
    import json

    from aegisflow.context.outputs import OutputRejected, Problem
    from aegisflow.runtime.submit import OutputBox

    def refuse(name, draft):
        raise OutputRejected((Problem("package.json", code),))

    with running(outputs=OutputBox(frozenset({"requirements"}), refuse)) as (_, client, _, _, _):
        result = call(client, "submit_output", {"name": "requirements", "content": "ok"})["result"]
        problem = json.loads(result["content"][0]["text"])["problems"][0]
        assert problem["code"] == code and problem["message"] and code not in problem["message"]


@pytest.mark.parametrize(
    ("code", "words"),
    [
        ("package_undeclared", "Gỡ gói"),
        ("manifest_invalid", "không đọc được"),
        ("manifest_limit", "giới hạn"),
        ("package_known", "đã biết"),
        ("package_existing", "đã có trong project"),
        ("package_duplicate", "liệt kê nhiều lần"),
    ],
)
def test_agent_package_message_also_has_vietnamese(code, words):
    from aegisflow.context.package_messages import MESSAGES

    assert words in MESSAGES[code]


def test_code_map_tool_advertises_queries_and_usage():
    with running(code_map=lambda *_: ToolOutput(0, "map", "", False, False)) as (
        _,
        client,
        _,
        _,
        _,
    ):
        tools = client.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        ).json()["result"]["tools"]
        tool = next(tool for tool in tools if tool["name"] == "code_map")
        description = tool["description"]
        for guidance in (
            "Read-only",
            "before searching",
            "definitions",
            "callers",
            "importers",
            "related tests",
            "signature",
            "renaming",
            "literal strings",
            "config values",
            "comments",
            "file already known",
            "Links are guesses",
            "an empty answer is not proof that nothing uses a symbol",
        ):
            assert guidance in description
        properties = tool["inputSchema"]["properties"]
        assert properties["kind"]["enum"] == ["def", "outline", "importers", "callers", "tests"]
        for meaning in (
            "def: where a symbol is defined",
            "outline: symbols of a file",
            "importers: who imports a file or module",
            "callers: who calls a function",
            "tests: tests related to a symbol",
        ):
            assert meaning in properties["kind"]["description"]
        for subject in (
            "def/callers/tests: symbol name",
            "Class.method",
            "file.py:symbol",
            "outline: repository-relative file path",
            "importers: file path or module name",
        ):
            assert subject in properties["name"]["description"]
        assert set(tool["inputSchema"]["required"]) == {"kind", "name"}


def test_code_map_tool_limits_and_revocation():
    calls = []
    activities = []
    with running(
        code_map=lambda kind, name: calls.append((kind, name)) or ToolOutput(0, "map", "", False, False),
        on_activity=activities.append,
    ) as (broker, client, _, receipts, epoch):
        assert "mcp__broker__code_map" in broker.offered_tools
        assert call(client, "code_map", {"kind": "cycles", "name": "x"})["result"]["isError"]
        for _ in range(20):
            response = call(client, "code_map", {"kind": "def", "name": "x"})
            assert not response["result"].get("isError", False)
            assert "an empty answer is not proof that nothing uses it" in str(response)
        assert call(client, "code_map", {"kind": "def", "name": "x"})["result"]["isError"]
        assert len(calls) == 20
        assert activities and receipts[-1][0].error_code == "question_limit"
        epoch[0] = 2
        assert call(client, "code_map", {"kind": "def", "name": "x"})["result"]["isError"]
        assert len(calls) == 20


def test_code_map_absent_without_callback():
    with running() as (broker, client, *_):
        assert "mcp__broker__code_map" not in broker.offered_tools
        assert call(client, "code_map", {"kind": "def", "name": "x"})["result"]["isError"]


def test_code_map_result_is_limited_masked_and_records_only_metadata():
    secret = "sk-" + "x" * 48
    activities = []
    with running(
        code_map=lambda *_: ToolOutput(0, secret + "\n" + "z" * 40000, "", False, False),
        on_activity=activities.append,
    ) as (_, client, _, receipts, _):
        response = call(client, "code_map", {"kind": "def", "name": "work"})
        rendered = str(response)
        assert secret not in rendered
        assert len(rendered) < 20000
        assert "an empty answer is not proof that nothing uses it" in rendered
        assert receipts[-1][0].kind == "file_read"
        assert activities[-1].label == "code map" and activities[-1].ended is not None
        assert secret not in str(activities)


def test_code_map_limit_applies_to_parallel_questions():
    from concurrent.futures import ThreadPoolExecutor

    invoked = []
    with running(
        code_map=lambda kind, name: invoked.append(name) or ToolOutput(0, "ok", "", False, False)
    ) as (_, client, _, _, _):
        with ThreadPoolExecutor(max_workers=24) as pool:
            responses = list(
                pool.map(lambda _: call(client, "code_map", {"kind": "def", "name": "work"}), range(24))
            )
    assert len(invoked) == 20
    assert sum(bool(response["result"].get("isError")) for response in responses) == 4


def test_code_map_masks_secret_split_between_streams():
    secret = "sk-" + "a" * 24
    with running(code_map=lambda *_: ToolOutput(0, secret[:10], secret[10:], False, False)) as (
        _,
        client,
        _,
        _,
        _,
    ):
        response = call(client, "code_map", {"kind": "def", "name": "work"})
        text = str(response)
        assert secret[:10] not in text and secret[10:] not in text
        assert "output withheld" in text


def test_waiting_code_map_question_stops_with_stage():
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
    responses = []

    def query(kind, name):
        entered.set()
        assert release.wait(5)
        return ToolOutput(0, "ok", "", False, False)

    with running(code_map=query, code_map_stop=stopped.is_set) as (_, client, _, _, _):
        first = threading.Thread(target=lambda: call(client, "code_map", {"kind": "def", "name": "one"}))
        second = threading.Thread(
            target=lambda: responses.append(call(client, "code_map", {"kind": "def", "name": "two"}))
        )
        first.start()
        try:
            assert entered.wait(2)
            second.start()
            stopped.set()
            second.join(2)
            assert not second.is_alive()
            assert responses[0]["result"]["isError"]
        finally:
            release.set()
            first.join(5)
            if second.ident is not None:
                second.join(5)
        assert not first.is_alive() and not second.is_alive()
