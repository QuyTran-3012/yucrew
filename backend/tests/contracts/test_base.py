from datetime import UTC, datetime, timedelta, timezone
from typing import Any, cast

import pytest
from pydantic import ValidationError

from aegisflow.contracts.base import Contract, GitSha, RequestKey, Sha256, TaskKey, canonical_json, digest_of


def test_digest_ignores_key_order_only():
    assert canonical_json({"b": 1, "a": "ă"}) == '{"a":"ă","b":1}'.encode()
    assert canonical_json({"a": "a\r\n"}) != canonical_json({"a": "a\n"})


def test_canonical_json_rejects_nan():
    with pytest.raises(ValueError):
        canonical_json({"x": float("nan")})


def test_canonical_json_rejects_non_json_and_non_string_keys():
    for value in ({1: "x"}, {"x": float("inf")}, {"x": object()}):
        with pytest.raises((ValueError, TypeError)):
            canonical_json(value)
    assert canonical_json("é") != canonical_json("e\u0301")


def test_manifest_not_mutable_after_hash():
    class Manifest(Contract):
        items: tuple[str, ...]
        mapping: dict[str, str]

    manifest = Manifest(items=("a",), mapping={"a": "b"})
    before = digest_of(manifest)
    with pytest.raises((ValidationError, TypeError, AttributeError)):
        manifest.items += ("b",)
    manifest.mapping["a"] = "c"
    assert digest_of(manifest) != before


def test_digest_exclude_and_utc():
    class Record(Contract):
        when: datetime
        value: int

    a = Record(when=datetime(2020, 1, 1, tzinfo=UTC), value=1)
    b = Record(when=datetime(2020, 1, 1, 7, tzinfo=timezone(timedelta(hours=7))), value=2)
    assert digest_of(a, exclude={"value"}) == digest_of(b, exclude={"value"})
    with pytest.raises(ValueError):
        digest_of(a, exclude={"missing"})
    with pytest.raises(ValidationError):
        Record(when=datetime(2020, 1, 1), value=1)


def test_identifier_patterns():
    from pydantic import TypeAdapter

    for typ, valid, invalid in (
        (GitSha, "a" * 40, "A" * 40),
        (Sha256, "a" * 64, "a" * 40),
        (RequestKey, "REQ-1", "REQ-a"),
        (TaskKey, "TASK-1", "TASK-"),
    ):
        adapter = TypeAdapter(cast(Any, typ))
        assert adapter.validate_python(valid) == valid
        with pytest.raises(ValidationError):
            adapter.validate_python(invalid)


def test_nested_datetimes_are_normalized():
    class Record(Contract):
        times: tuple[datetime, ...]

    a = Record(times=(datetime(2020, 1, 1, tzinfo=UTC),))
    b = Record(times=(datetime(2020, 1, 1, 7, tzinfo=timezone(timedelta(hours=7))),))
    assert digest_of(a) == digest_of(b)
    with pytest.raises(ValidationError):
        Record(times=(datetime(2020, 1, 1),))


def contract_examples():
    from aegisflow.contracts.entities import Approval, ApprovalCarryover, Attempt, Request, StageRun, Task
    from aegisflow.contracts.repositories import RepositoryBinding, RepositoryOperation, RepositoryPermissions

    permissions = RepositoryPermissions(can_read=True)
    return [
        Request.model_validate(
            dict(request_id="r", project_id="p", key="REQ-1", status="planning", revision=1)
        ),
        Task.model_validate(
            dict(task_id="t", project_id="p", request_id="r", key="TASK-1", status="planned", revision=1)
        ),
        StageRun.model_validate(
            dict(
                stage_run_id="s",
                project_id="p",
                request_id="r",
                stage_id="example",
                scope="task",
                task_id="t",
                revision=1,
                status="queued",
            )
        ),
        Attempt.model_validate(
            dict(attempt_id="a", stage_run_id="s", generation=0, policy_epoch=0, cli="c", model="m")
        ),
        Approval.model_validate(
            dict(
                project_id="p",
                request_id="r",
                gate_run_id="g",
                gate="pr",
                target_id="t",
                revision=1,
                digest="a" * 64,
                decision="approved",
                actor_id="u",
                repo="o/r",
                pr_number=1,
                target_branch="main",
                base_sha="a" * 40,
                head_sha="b" * 40,
                evidence_digest="c" * 64,
            )
        ),
        ApprovalCarryover.model_validate(
            dict(
                approval_id="a",
                gate="plan",
                from_base_sha="a" * 40,
                to_base_sha="b" * 40,
                changed_paths=(),
                rule_version="1",
                overlap=(),
                patch_applies=True,
                refactor_ui=False,
            )
        ),
        permissions,
        RepositoryBinding.model_validate(
            dict(
                repository_id="r",
                project_id="p",
                github_repo_id=1,
                url="https://github.com/o/r",
                default_branch="main",
                profile_ref="p",
                permissions=permissions,
                permission_revision=1,
                epoch=0,
                revision=1,
                status="registered",
                check_source="remote",
                error_code="none",
            )
        ),
        RepositoryOperation.model_validate(
            dict(
                operation_id="o",
                repository_id="r",
                project_id="p",
                action="sync",
                status="running",
                epoch=0,
                error_code="none",
                trace_id="t",
            )
        ),
    ]


@pytest.mark.parametrize("model", contract_examples(), ids=lambda model: type(model).__name__)
@pytest.mark.parametrize("mode", ["python", "json"])
def test_contract_round_trip(model, mode):
    if mode == "python":
        restored = type(model).model_validate(model.model_dump())
    else:
        restored = type(model).model_validate_json(model.model_dump_json())
    assert restored == model
    assert digest_of(restored) == digest_of(model)


def test_strict_counts_flags_and_identifiers():
    identifiers = {
        "repo",
        "target_branch",
        "default_branch",
        "profile_ref",
        "rule_version",
        "cli",
        "model",
        "error_code",
        "trace_id",
        "check_source",
    }
    counts = {
        "revision",
        "permission_revision",
        "generation",
        "policy_epoch",
        "epoch",
        "pr_number",
        "github_repo_id",
    }
    flags = {"patch_applies", "refactor_ui", "can_read", "can_push", "can_open_pr"}
    for model in contract_examples():
        for name in type(model).model_fields:
            if name.endswith("_id") and name != "github_repo_id" or name in identifiers:
                invalid = ("", " x", "x ")
            elif name in counts:
                invalid = (True, "1", -1)
            elif name in flags:
                invalid = (1, "yes")
            else:
                continue
            for value in invalid:
                with pytest.raises(ValidationError):
                    type(model).model_validate(model.model_dump() | {name: value})


@pytest.mark.parametrize("value", [" observation\n", "\ntext\t", "Unicode: ă\n"])
def test_text_preserves_nonblank_content(value):
    from pydantic import TypeAdapter

    from aegisflow.contracts.base import Id, Text

    adapter = TypeAdapter(Text)
    assert adapter.validate_python(value) == value
    assert adapter.validate_json(adapter.dump_json(value)) == value
    with pytest.raises(ValidationError):
        TypeAdapter(Id).validate_python(value)


@pytest.mark.parametrize("value", ["", " \t\r\n", "\u2003", 1, True, None])
def test_text_rejects_blank_or_non_string(value):
    from pydantic import TypeAdapter

    from aegisflow.contracts.base import Text

    with pytest.raises(ValidationError):
        TypeAdapter(Text).validate_python(value)


def test_shared_frozen_map_is_inline_and_preserves_digest():
    from aegisflow.contracts.base import FrozenMap, Id

    class Record(Contract):
        values: FrozenMap[Id, tuple[Id, ...]]

    source = {"names": ["first"]}
    model = Record.model_validate({"values": source})
    before = digest_of(model)
    source["names"].append("second")
    assert model.values["names"] == ("first",)
    mutable: Any = model.values
    with pytest.raises(TypeError):
        mutable["names"] = ()
    assert Record.model_validate(model.model_dump()) == model
    assert Record.model_validate_json(model.model_dump_json()) == model
    assert digest_of(model) == before
    schema = Record.model_json_schema()
    assert "$ref" not in schema["properties"]["values"]
    assert not any("FrozenMap" in name for name in schema.get("$defs", {}))
