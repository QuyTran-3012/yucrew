from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from aegisflow.contracts.execution import (
    CapabilityManifest,
    CommandBinding,
    ControllerEvent,
    NetworkEndpoint,
    ProcessReceipt,
    StreamEvent,
    ToolReceipt,
    ToolResult,
    binding_matches,
)

DIGEST = "a" * 64
OTHER_DIGEST = "b" * 64
ATTEMPT = {"attempt_id": "attempt", "generation": 1, "policy_epoch": 2}


def binding(**updates):
    return CommandBinding.model_validate(
        {
            "policy_epoch": 2,
            "argv": ("pytest", "-q"),
            "executable_digest": DIGEST,
            "cwd": "/sandbox/work",
            "env_profile": "test",
            "image_digest": DIGEST,
            **updates,
        }
    )


def test_binding_reports_each_changed_field():
    original = binding()
    alternatives = {
        "policy_epoch": 3,
        "argv": ("pytest",),
        "executable_digest": OTHER_DIGEST,
        "cwd": "/sandbox/other",
        "env_profile": "other",
        "image_digest": OTHER_DIGEST,
    }
    assert set(alternatives) == set(CommandBinding.model_fields)
    for field, value in alternatives.items():
        assert binding_matches(original, binding(**{field: value})) == [field]
    assert binding_matches(original, original) == []
    assert binding_matches(original, binding(**alternatives)) == list(CommandBinding.model_fields)


@pytest.mark.parametrize(
    "updates",
    [
        {"argv": ()},
        {"argv": ("bad\x00arg",)},
        {"cwd": "relative"},
        {"cwd": "/sandbox/../else"},
        {"cwd": "//host/path"},
        {"executable_digest": "bad"},
        {"env_profile": ""},
    ],
)
def test_bad_bindings(updates):
    with pytest.raises(ValidationError):
        binding(**updates)


def test_manifest():
    manifest = CapabilityManifest(
        **ATTEMPT,
        cli="cli",
        cli_version="1",
        os="linux",
        tools=("read", "write"),
        network_allowlist=(NetworkEndpoint(host="example.org", port=443),),
        config_digest=DIGEST,
        image_digest=DIGEST,
    )
    assert_roundtrip(manifest)
    for tools in (("write", "read"), ("read", "read")):
        with pytest.raises(ValidationError):
            CapabilityManifest.model_validate({**manifest.model_dump(), "tools": tools})
    with pytest.raises(ValidationError):
        NetworkEndpoint(host="example.org", port=0)


@pytest.mark.parametrize(
    "exit_code,extinction,clean,reconcile",
    [
        (0, "confirmed", True, False),
        (0, "survivors", False, True),
        (0, "unknown", False, True),
        (None, "confirmed", False, False),
        (1, "confirmed", False, False),
    ],
)
def test_process(exit_code, extinction, clean, reconcile):
    receipt = ProcessReceipt(**ATTEMPT, exit_code=exit_code, extinction=extinction)
    assert receipt.is_clean is clean
    assert receipt.needs_reconciliation is reconcile
    assert_roundtrip(receipt)


def receipt(**updates):
    return ToolReceipt.model_validate(
        {
            **ATTEMPT,
            "kind": "test",
            "raw_ref": "raw",
            "projection_ref": "projection",
            "exit_code": 1,
            "executed": 3,
            "passed": 2,
            "failed": 1,
            "skipped": 4,
            "projection": {"exit_code": 1, "executed": 3, "passed": 2, "failed": 1, "skipped": 4},
            **updates,
        }
    )


def test_projection_keeps_exit_and_counts():
    obj = receipt()
    assert_roundtrip(obj)
    for field in ("exit_code", "executed", "passed", "failed", "skipped"):
        with pytest.raises(ValidationError):
            receipt(**{field: None})
        projection = obj.projection.model_dump()
        projection[field] += 1
        with pytest.raises(ValidationError):
            receipt(projection=projection)
    with pytest.raises(ValidationError):
        receipt(executed=4)
    with pytest.raises(ValidationError):
        receipt(raw_ref=None)
    with pytest.raises(ValidationError):
        receipt(kind="command", exit_code=None)
    with pytest.raises(ValidationError):
        receipt(projection={**obj.projection.model_dump(), "error_code": "other"})
    assert_roundtrip(ToolResult(exit_code=0))


def assert_roundtrip(obj):
    assert type(obj).model_validate(obj.model_dump()) == obj
    assert type(obj).model_validate_json(obj.model_dump_json()) == obj


def test_events():
    controller = ControllerEvent(
        **ATTEMPT,
        controller_instance_id="controller",
        run_id="run",
        seq=1,
        at=datetime.now(UTC),
        type="started",
        payload={"data": [1, {"ok": True}]},
    )
    stream = StreamEvent(
        **ATTEMPT,
        project_id="project",
        stream_seq=1,
        schema_version="1",
        type="progress",
        payload={"detail": [{"status": "ok"}]},
    )
    assert_roundtrip(controller)
    assert_roundtrip(stream)
    for key in ("prompt", "output", "content", "stderr", "stdout", "token", "secret", "password"):
        with pytest.raises(ValidationError):
            StreamEvent.model_validate({**stream.model_dump(), "payload": {"nested": [{key: "x"}]}})
    with pytest.raises(ValidationError):
        ControllerEvent.model_validate({**controller.model_dump(), "at": "2026-01-01T00:00:00"})
    with pytest.raises(ValidationError):
        StreamEvent.model_validate({**stream.model_dump(), "stream_seq": 0})


def test_raw_and_projection_references_are_distinct():
    with pytest.raises(ValidationError):
        receipt(projection_ref="raw")


def test_binding_is_approved_before_attempt():
    approved = binding()
    assert_roundtrip(approved)
    assert set(CommandBinding.model_fields) == {
        "argv",
        "executable_digest",
        "cwd",
        "env_profile",
        "image_digest",
        "policy_epoch",
    }
    for attempt_id, generation in (("first", 1), ("later", 8)):
        attempt_context = {"attempt_id": attempt_id, "generation": generation}
        actual = binding(**approved.model_dump())
        assert attempt_context["attempt_id"] and attempt_context["generation"]
        assert binding_matches(approved, actual) == []
    with pytest.raises(ValidationError):
        binding(attempt_id="attempt")


def test_project_stream_and_attempt_pair():
    stream = StreamEvent(project_id="project", stream_seq=1, schema_version="1", type="approval", payload={})
    assert stream.attempt_id is None and stream.generation is None and stream.policy_epoch is None
    assert_roundtrip(stream)
    for values in ({"attempt_id": "attempt"}, {"generation": 1}):
        with pytest.raises(ValidationError):
            StreamEvent.model_validate({**stream.model_dump(), **values})
    attempt_event = StreamEvent.model_validate({**stream.model_dump(), "attempt_id": "a", "generation": 0})
    assert_roundtrip(attempt_event)


@pytest.mark.parametrize("kind", ["Test", "tests", "unknown"])
def test_tool_kind_is_closed(kind):
    with pytest.raises(ValidationError):
        receipt(kind=kind)


@pytest.mark.parametrize("key", ["Token", "STDOUT", "PrOmPt", "SeCrEt"])
def test_stream_rejects_keys_case_insensitively(key):
    with pytest.raises(ValidationError):
        StreamEvent(
            **ATTEMPT,
            project_id="p",
            stream_seq=1,
            schema_version="1",
            type="event",
            payload={"nested": [{key: "value"}]},
        )


@pytest.mark.parametrize("kind", ["file_read", "file_write", "command", "test"])
def test_supported_tool_kinds(kind):
    assert_roundtrip(receipt(kind=kind))
