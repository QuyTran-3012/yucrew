"""Hỏi CLI trong hộp cô lập, không mang dữ liệu hay công cụ của project."""

import hashlib
import json
from datetime import UTC, datetime

from aegisflow.ask_manager.provider import Answered, NotSent, Refused, Unknown
from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.usage import UsageRecord
from aegisflow.runtime.cli_check import run_id, run_isolated
from aegisflow.runtime.run_usage import usage_records
from aegisflow.runtime.spool import replay

_TEXT_LIMIT = 256 * 1024


def answer_id(call_id: str) -> str:
    """Mượn đăng nhập bằng run_id(answer_id(call_id)) trước khi gọi answer."""
    return "check" + hashlib.sha256(call_id.encode()).hexdigest()[:32]


def _tool(value):
    if isinstance(value, list):
        return any(_tool(item) for item in value)
    if isinstance(value, dict):
        if value.get("type") in (
            "tool_use",
            "server_tool_use",
            "command_execution",
            "mcp_tool_call",
            "file_change",
            "web_search",
            "function_call",
            "custom_tool_call",
        ):
            return True
        return any(_tool(item) for item in value.values())
    return False


def _classify(outcome, driver, attempted_tool, *, binary, model, call_id, secret):
    if attempted_tool or outcome.extinction != "confirmed":
        return Unknown(code="protocol")
    if outcome.reason in ("stopped", "timeout"):
        return Unknown(code=outcome.reason)
    if outcome.reason != "exited":
        return Unknown(code="protocol")
    if outcome.spool_path.stat().st_size > 17 * 1024 * 1024:
        return Unknown(code="protocol")
    batch = replay(outcome.spool_path, 0)
    if batch.torn or any(frame.payload == b"[spool truncated]" for frame in batch.frames):
        return Unknown(code="protocol")
    raw = b"".join(frame.payload for frame in batch.frames if frame.kind == "stdout")
    stdout = raw.decode("utf-8")
    refusal = driver.refusal(raw)
    events = []
    for line in stdout.split("\n"):
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except ValueError:
            if (
                refusal is None
                or refusal.kind != "auth"
                or not line.strip().lower().startswith("not logged in")
            ):
                return Unknown(code="protocol")
    if any(not isinstance(event, dict) or _tool(event) for event in events):
        return Unknown(code="protocol")
    if refusal is not None:
        codes = {"auth": "key", "quota": "quota", "rate_limit": "rate_limited", "model": "model_missing"}
        code = codes.get(refusal.kind)
        return Refused(code=code, returns_at=refusal.resets_at) if code else Unknown(code="protocol")
    if outcome.exit_code != 0:
        return Unknown(code="protocol")
    text = None
    truncated = False
    if driver.cli == "claude":
        results = tuple(event for event in events if event.get("type") == "result")
        if len(results) != 1 or results[0].get("is_error") is not False:
            return Unknown(code="protocol")
        text = results[0].get("result")
        truncated = results[0].get("stop_reason") == "max_tokens"
    else:
        if not events or events[-1].get("type") != "turn.completed":
            return Unknown(code="protocol")
        for event in events:
            item = event.get("item")
            if event.get("type") in ("turn.failed", "error"):
                return Unknown(code="protocol")
            if (
                isinstance(item, dict)
                and event.get("type") == "item.completed"
                and item.get("type") == "agent_message"
            ):
                text = item.get("text")
    if not isinstance(text, str) or not text.strip() or len(text.encode()) > _TEXT_LIMIT:
        return Unknown(code="protocol")
    masked = text.encode()
    if secret and secret.removesuffix(b"\n"):
        masked = masked.replace(secret.removesuffix(b"\n"), b"[redacted]")
    text = mask_secrets(masked).decode("utf-8")
    version = driver.adapter_version(binary.version)
    parsed = driver.usage(version, stdout, outcome.home_path)
    records = usage_records(
        parsed.model_copy(
            update={
                "samples": tuple(
                    sample.model_copy(update={"call_key": call_id}) for sample in parsed.samples
                ),
            }
        )
    )
    # Mỗi mẫu là tổng của một lần gọi; thiếu một phần thì tổng phần đó vẫn chưa biết.
    fields = (
        "input_total",
        "input_uncached",
        "cache_read",
        "cache_write",
        "output_total",
        "reasoning_output",
        "reported_cost",
    )
    counters = {}
    for field in fields:
        values = tuple(getattr(record, field) for record in records)
        counters[field] = sum(values) if values and all(value is not None for value in values) else None
    usage = UsageRecord(
        provider="anthropic" if driver.cli == "claude" else "openai",
        cli=driver.cli,
        model=model,
        adapter_version=version,
        adapter_namespace="ask_manager",
        adapter_call_key=call_id,
        observed_at=datetime.now(UTC),
        **counters,
    )
    return Answered(text=text, usage=usage, truncated=truncated)


def answer(
    docker,
    data_dir,
    *,
    cli,
    binary,
    credential,
    model,
    system: str,
    messages,
    output_tokens,
    call_id,
    stop,
    timeout_s,
    secret=None,
    loan=None,
    test_endpoint=None,
    network=None,
) -> Answered | NotSent | Refused | Unknown:
    try:
        if type(output_tokens) is not int or output_tokens <= 0:
            return NotSent(code="protocol")
        identifier = answer_id(call_id)
        if loan is not None and loan.run_id != run_id(identifier):
            return NotSent(code="protocol")
        prompt = json.dumps(
            {
                "system": system,
                "messages": tuple({"role": message.role, "content": message.content} for message in messages),
                "output_tokens": output_tokens,
            },
            ensure_ascii=False,
        )
    except (ValueError, TypeError, AttributeError):
        return NotSent(code="protocol")
    return run_isolated(
        docker,
        data_dir,
        cli=cli,
        binary=binary,
        credential=credential,
        model=model,
        prompt=prompt,
        stop=stop,
        timeout_s=timeout_s,
        secret=secret,
        loan=loan,
        test_endpoint=test_endpoint,
        network=network,
        stop_before_start=True,
        check_id=identifier,
        output_tokens=output_tokens,
        classify=lambda outcome, driver, attempted: _classify(
            outcome,
            driver,
            attempted,
            binary=binary,
            model=model,
            call_id=call_id,
            secret=secret,
        ),
        failed=lambda invoked, code: Unknown(code=code) if invoked else NotSent(code=code),
    )
