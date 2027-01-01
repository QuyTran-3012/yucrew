import errno
import hashlib
import hmac
import json
import logging
import os
import secrets
import socket
import stat
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from typing import Annotated, Any, Literal, Protocol
from uuid import uuid4

import uvicorn
from mcp import MCPError
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, ListResourcesResult, ListResourceTemplatesResult, TextContent
from pydantic import Field

from aegisflow.context.outputs import OutputRejected
from aegisflow.context.package_messages import MESSAGES
from aegisflow.context.projection import DEFAULT_MANDATORY, ProjectionLimits, mask_secrets, project_result
from aegisflow.contracts.base import canonical_json
from aegisflow.contracts.execution import ToolReceipt, ToolResult
from aegisflow.runtime.activity import Activity
from aegisflow.runtime.binding import BoundCommand, spawn_bound
from aegisflow.runtime.output import ToolOutput
from aegisflow.runtime.submit import OutputBox

log = logging.getLogger(__name__)


class ToolSandbox(Protocol):
    def run(
        self,
        argv: list[str],
        timeout_s: int,
        cwd: str = "/workspace",
        env: Mapping[str, str] | None = None,
    ) -> ToolOutput: ...
    def read_file(self, path: str) -> ToolOutput: ...
    def write_file(self, path: str, content: str) -> ToolOutput: ...


@dataclass(frozen=True)
class BrokerScope:
    attempt_id: str
    generation: int
    policy_epoch: int


class Broker:
    def __init__(
        self,
        sandbox: ToolSandbox,
        *,
        socket_path: str,
        scope: BrokerScope,
        allow_write: bool,
        commands: Mapping[str, BoundCommand] | None,
        rebind: Callable[[str], BoundCommand],
        epoch_now: Callable[[], int],
        on_receipt: Callable[[ToolReceipt, bytes | None], None],
        store_raw: Callable[[bytes], str] | None = None,
        outputs: OutputBox | None = None,
        on_activity: Callable[[Activity], None] | None = None,
        code_map: Callable[[str, str], ToolOutput] | None = None,
        code_map_stop: Callable[[], bool] = lambda: False,
    ):
        self.sandbox, self.socket_path, self.scope = sandbox, str(socket_path), scope
        self.commands, self.rebind, self.epoch_now, self.on_receipt = commands, rebind, epoch_now, on_receipt
        self.store_raw = store_raw
        self.outputs = outputs
        self.on_activity = on_activity
        self.token = secrets.token_urlsafe(32)
        self._revoked = False
        self._lock = threading.Lock()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._socket: socket.socket | None = None
        self.offered_tools = tuple(
            sorted(
                "mcp__broker__" + name
                for name in (
                    ("read_file", "run_command", "write_file")
                    if allow_write
                    else ("read_file", "run_command")
                )
                + (("submit_output",) if outputs is not None else ())
                + (("code_map",) if code_map is not None else ())
            )
        )
        mcp = MCPServer("broker", log_level=None)

        @mcp.tool()
        def read_file(path: str) -> dict[str, Any]:
            return self._invoke("file_read", lambda: sandbox.read_file(path), f"read {path}")

        if code_map is not None:
            question_lock = threading.Lock()
            question_count = 0

            @mcp.tool(
                name="code_map",
                description=(
                    "Read-only code map lookups. Use before searching the repository by text for "
                    "definitions, callers, importers or related tests, and before changing a signature "
                    "or renaming a symbol. Skip for literal strings, config values, comments or "
                    "reading a file already known. Links are guesses; verify in source; "
                    "an empty answer is not proof that nothing uses a symbol."
                ),
            )
            def code_map_tool(
                kind: Annotated[
                    Literal["def", "outline", "importers", "callers", "tests"],
                    Field(
                        description=(
                            "def: where a symbol is defined; outline: symbols of a file; "
                            "importers: who imports a file or module; callers: who calls a function; "
                            "tests: tests related to a symbol via recorded calls "
                            "(including calls to its members)."
                        )
                    ),
                ],
                name: Annotated[
                    str,
                    Field(
                        description=(
                            "def/callers/tests: symbol name, optionally Class.method or file.py:symbol; "
                            "outline: repository-relative file path; "
                            "importers: file path or module name (e.g. pkg.store). "
                            "Ambiguous names may need qualification."
                        )
                    ),
                ],
            ) -> dict[str, Any]:
                def run() -> ToolOutput:
                    nonlocal question_count
                    if kind not in ("def", "outline", "importers", "callers", "tests"):
                        raise _Refused("invalid_kind")
                    while not question_lock.acquire(timeout=0.1):
                        if code_map_stop() or not self._valid():
                            raise _Refused("revoked")
                    try:
                        if code_map_stop() or not self._valid():
                            raise _Refused("revoked")
                        if question_count >= 20:
                            raise _Refused("question_limit")
                        question_count += 1
                        result = code_map(kind, name)
                        if code_map_stop():
                            raise _Refused("revoked")
                    finally:
                        question_lock.release()
                    stdout, stderr = result.stdout.encode(), result.stderr.encode()
                    safe_stdout, safe_stderr = mask_secrets(stdout), mask_secrets(stderr)
                    if mask_secrets(safe_stdout + safe_stderr) != safe_stdout + safe_stderr:
                        safe_stdout, safe_stderr = b"[output withheld]", b""
                    return replace(
                        result,
                        stdout="an empty answer is not proof that nothing uses it\n" + safe_stdout.decode(),
                        stderr=safe_stderr.decode(),
                    )

                return self._invoke("file_read", run, "code map", budget=8192)

        @mcp.tool()
        def run_command(argv: list[str], timeout_s: int) -> dict[str, Any]:
            def run() -> ToolOutput:
                if (
                    not argv
                    or any(not isinstance(a, str) or "\x00" in a for a in argv)
                    or type(timeout_s) is not int
                    or not 1 <= timeout_s <= 600
                ):
                    raise _Refused("invalid_command")
                if self.commands is None:
                    return sandbox.run(argv, timeout_s, env=None)
                command = next((c for c in self.commands.values() if c.binding.argv == tuple(argv)), None)
                if command is None:
                    raise _Refused("command_not_approved")
                actual = self.rebind(command.command_id)
                if dict(actual.env) != dict(command.env):
                    raise _Refused("binding_mismatch")
                return spawn_bound(
                    command.binding,
                    actual.binding,
                    lambda: sandbox.run(argv, timeout_s, cwd=command.binding.cwd, env=actual.env),
                )

            return self._invoke("command", run, "$ " + " ".join(map(str, argv)))

        if allow_write:

            @mcp.tool()
            def write_file(path: str, content: str) -> dict[str, Any]:
                return self._invoke("file_write", lambda: sandbox.write_file(path, content), f"write {path}")

        if outputs is not None:

            def submit_output(name: str, content: str) -> dict[str, Any]:
                def run() -> dict[str, Any]:
                    outputs.submit(name, content, still_valid=self._valid)
                    return {"accepted": name, "missing": list(outputs.missing())}

                return self._invoke("file_write", run, f"submit {name}")

            submit_output.__doc__ = (
                "Submit one finished output of this run; allowed names: "
                + ", ".join(sorted(outputs.kinds))
                + "."
            )
            mcp.tool()(submit_output)

        async def empty_resources(context: Any, params: Any) -> ListResourcesResult:
            return ListResourcesResult(resources=[])

        async def empty_templates(context: Any, params: Any) -> ListResourceTemplatesResult:
            return ListResourceTemplatesResult.model_validate({"resourceTemplates": []})

        async def refuse_resource(context: Any, params: Any) -> Any:
            raise MCPError(-32601, "resource_refused")

        for method, callback in (
            ("resources/list", empty_resources),
            ("resources/templates/list", empty_templates),
            ("resources/read", refuse_resource),
        ):
            entry = mcp._lowlevel_server._request_handlers[method]
            mcp._lowlevel_server._request_handlers[method] = replace(entry, handler=callback)

        handler = mcp._lowlevel_server._request_handlers["tools/call"]

        async def dispatch(context: Any, params: Any) -> Any:
            tool = mcp._tool_manager.get_tool(params.name)
            arguments = params.arguments or {}
            if tool is None:
                return self._refusal("command", "unknown_tool")
            if not _valid_arguments(tool.parameters, arguments):
                return self._refusal("command", "invalid_arguments")
            result = await handler.handler(context, params)
            if params.name == "submit_output" and isinstance(result, CallToolResult) and result.is_error:
                for item in result.content:
                    if isinstance(item, TextContent) and ": {" in item.text:
                        item.text = item.text[item.text.index("{") :]
            return result

        mcp._lowlevel_server._request_handlers["tools/call"] = replace(handler, handler=dispatch)
        app = mcp.streamable_http_app(stateless_http=True, json_response=True)
        expected = ("Bearer " + self.token).encode()

        async def authorized(scope: Any, receive: Any, send: Any) -> None:
            if scope["type"] == "http":
                values = [v for k, v in scope["headers"] if k.lower() == b"authorization"]
                if len(values) != 1 or not hmac.compare_digest(values[0], expected):
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 401,
                            "headers": [(b"www-authenticate", b"Bearer")],
                        }
                    )
                    await send({"type": "http.response.body", "body": b"Unauthorized"})
                    return
            await app(scope, receive, send)

        self._app = authorized

    def _valid(self) -> bool:
        with self._lock:
            return not self._revoked and self.epoch_now() == self.scope.policy_epoch

    def _refusal(self, kind: str, error: str) -> CallToolResult:
        try:
            self._invoke(kind, lambda: (_ for _ in ()).throw(_Refused(error)))
        except ToolError as exc:
            return CallToolResult(content=[TextContent(type="text", text=str(exc))], is_error=True)
        raise AssertionError("refusal unexpectedly executed")

    def _show(self, activity: Activity) -> None:
        if self.on_activity is None:
            return
        try:
            self.on_activity(activity)
        except Exception as error:  # nhật ký chỉ để xem, hỏng thì lượt chạy vẫn đi tiếp
            log.warning("activity_log_failed %s", type(error).__name__)

    def _invoke(
        self,
        kind: Any,
        operation: Callable[[], ToolOutput | dict[str, Any]],
        label: str | None = None,
        *,
        budget: int = 16384,
    ) -> dict[str, Any]:
        activity = None if label is None else Activity(uuid4().hex, label, time.time())
        if activity is not None:
            self._show(activity)
        output = None
        error = None
        problems = None
        try:
            if not self._valid():
                raise _Refused("revoked")
            output = operation()
            if not self._valid():
                raise _Refused("revoked")
        except _Refused as exc:
            error = str(exc)
        except OutputRejected as exc:
            error = "output_rejected"
            problems = [
                {
                    "path": p.path,
                    "code": p.code,
                    **({"message": MESSAGES[p.code]} if p.code in MESSAGES else {}),
                }
                for p in exc.problems
            ]
        except ValueError as exc:
            error = (
                "invalid_path"
                if str(exc) == "invalid_path" and kind in ("file_read", "file_write")
                else "tool_failed"
            )
        except Exception:
            error = "tool_failed"
        answer: dict[str, Any] = output if isinstance(output, dict) else {}
        if isinstance(output, dict):
            output = None
        if output is not None and output.exit_code is None and error is None and kind == "command":
            error = "timed_out" if output.timed_out else "missing_exit_code"
        raw = None if output is None else (output.stdout + output.stderr).encode("utf-8")
        exit_code = None if output is None else output.exit_code
        result = ToolResult(exit_code=exit_code, error_code=error)
        if activity is not None:
            shown = exit_code if exit_code is not None else int(error is not None)
            self._show(replace(activity, exit_code=shown, error=error, ended=time.time()))
        if output is not None:
            streams = (output.stdout.encode(), output.stderr.encode())
            sizes = [len(stream) for stream in streams]
            total = sum(sizes)
            if total <= budget:
                limits = sizes
            elif min(sizes) <= budget // 2:
                small = sizes.index(min(sizes))
                limits = [budget - sizes[small], budget - sizes[small]]
                limits[small] = sizes[small]
            else:
                limits = [budget // 2, budget // 2]
            projected = [
                project_result(
                    stream,
                    exit_code,
                    ProjectionLimits(
                        max_bytes=limit, head_bytes=limit // 4, tail_bytes=limit // 2, match_bytes=limit // 4
                    ),
                    DEFAULT_MANDATORY,
                )
                for stream, limit in zip(streams, limits, strict=True)
            ]
            answer = {**asdict(output), "stdout": projected[0].text, "stderr": projected[1].text}
            omitted = {
                name: [item.model_dump() for item in projection.omitted]
                for name, projection in zip(("stdout", "stderr"), projected, strict=True)
                if projection.omitted
            }
            if omitted:
                answer["omitted"] = omitted
        projection_ref = hashlib.sha256(
            canonical_json({"answer": answer, "exit_code": exit_code, "error_code": error})
        ).hexdigest()
        try:
            raw_ref = None if raw is None else (self.store_raw(raw) if self.store_raw else uuid4().hex)
        except Exception:
            raise ToolError("receipt_failed") from None
        receipt = ToolReceipt(
            attempt_id=self.scope.attempt_id,
            generation=self.scope.generation,
            policy_epoch=self.scope.policy_epoch,
            kind=kind,
            raw_ref=raw_ref,
            projection_ref=projection_ref,
            projection=result,
            **result.model_dump(),
        )
        try:
            self.on_receipt(receipt, raw)
        except Exception:
            raise ToolError("receipt_failed") from None
        if error and error != "timed_out":
            raise ToolError(
                json.dumps({"error": error, "problems": problems}) if problems is not None else error
            )
        assert output is not None or answer
        return answer

    def revoke(self) -> None:
        with self._lock:
            self._revoked = True
        if self.outputs is not None:  # ngoài khóa: submit giữ khóa của hộp rồi mới hỏi _valid
            self.outputs.close()

    def start(self) -> "Broker":
        if self._server is not None:
            return self
        if len(os.fsencode(self.socket_path)) > 100:
            raise ValueError("socket_path_too_long")
        parent = os.path.dirname(self.socket_path) or "."
        os.makedirs(parent, mode=0o700, exist_ok=True)
        os.chmod(parent, 0o700)
        if os.path.lexists(self.socket_path):
            if not stat.S_ISSOCK(os.lstat(self.socket_path).st_mode):
                raise ValueError("socket_path_occupied")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                if probe.connect_ex(self.socket_path) != errno.ECONNREFUSED:
                    raise ValueError("socket_in_use")
            os.unlink(self.socket_path)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind(self.socket_path)
            os.chmod(self.socket_path, 0o600)
            sock.listen(128)
            self._socket = sock
            self._server = uvicorn.Server(uvicorn.Config(self._app, log_level="critical", access_log=False))
            self._thread = threading.Thread(target=self._server.run, kwargs={"sockets": [sock]}, daemon=True)
            self._thread.start()
            deadline = time.monotonic() + 10
            while not self._server.started:
                if not self._thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("broker_start_failed")
                time.sleep(0.01)
        except BaseException:
            self.stop()
            sock.close()
            raise
        return self

    def stop(self) -> None:
        self.revoke()
        if self._server is not None and self._thread is not None:
            self._server.should_exit = True
            self._thread.join(10)
            if self._thread.is_alive():
                raise RuntimeError("broker_stop_failed")
            self._server = None
        if self._socket is not None:
            self._socket.close()
            self._socket = None
            if os.path.lexists(self.socket_path) and stat.S_ISSOCK(os.lstat(self.socket_path).st_mode):
                os.unlink(self.socket_path)

    def __enter__(self) -> "Broker":
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.stop()


class _Refused(Exception):
    pass


def _valid_arguments(schema: Mapping[str, Any], arguments: Any) -> bool:
    """Kiểm tra schema ngay tại điểm phân phối MCP."""
    if type(arguments) is not dict or schema.get("type") != "object":
        return False
    properties = schema.get("properties", {})
    if set(arguments) - set(properties):
        return False
    if set(schema.get("required", ())) - set(arguments):
        return False
    for name, value in arguments.items():
        definition = properties.get(name, {})
        expected = definition.get("type")
        if expected == "string" and type(value) is not str:
            return False
        if expected == "integer" and (type(value) is not int or isinstance(value, bool)):
            return False
        if expected == "array":
            if type(value) is not list:
                return False
            item_type = definition.get("items", {}).get("type")
            if item_type == "string" and any(type(item) is not str for item in value):
                return False
    return True
