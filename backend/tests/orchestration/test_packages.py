"""Chính sách gói qua RoutedAdapter và CliAdapter với CLI giả, không Docker."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from aegisflow.context.outputs import OutputRejected
from aegisflow.contracts.artifacts import Plan
from aegisflow.delivery.git import apply_patch, commit_tree
from aegisflow.execution.task_source import TaskSource
from aegisflow.orchestration.outputs import file_name
from tests.delivery.test_checkpoints import patch
from tests.orchestration.test_routed_adapter import (
    ACCEPTANCE,
    HANDOFF,
    PLAN,
    Harness,
    outside,
    package_plan,
)
from tests.orchestration.test_routed_adapter import case as case
from tests.runtime.test_claude_adapter import fake_adapter


def cli(lab, tmp_path, monkeypatch, action, *, reason="exited"):
    def build(**options):
        lab.options.append(options)

        def controller(_docker, session, broker, **kwargs):
            assert session.prompt
            action(broker.outputs)
            return SimpleNamespace(extinction="confirmed", exit_code=0, reason=reason)

        options.pop("skills")
        adapter, _ = fake_adapter(tmp_path / "cli", monkeypatch, controller, **options)
        monkeypatch.setattr(adapter, "_remove", lambda *a: None)
        from aegisflow.runtime import cli_adapter

        monkeypatch.setattr(
            cli_adapter,
            "Broker",
            lambda *a, **kw: SimpleNamespace(
                outputs=kw["outputs"],
                offered_tools=(),
                stop=lambda: None,
            ),
        )
        return adapter

    lab.adapter.build = build


def set_file(lab, path, content):
    target = lab.copies[lab.item["data"].attempt_id] / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)


def submit(box, name, value):
    box.submit(name, json.dumps(value) if not isinstance(value, str) else value)


@pytest.mark.parametrize("mode", ["known", "existing", "duplicate", "no-reason", "outside", "no-library"])
def test_cli_plan_packages(engine, case, tmp_path, monkeypatch, mode):
    item = case("plan", {"package.json": '{"dependencies":{"socket.io":"1"}}'})
    item["data"] = item["data"].model_copy(
        update={"workflow": "small-change", "task_key": None, "artifacts": {}}
    )
    lab = Harness(engine, item, tmp_path, edit=False)
    if mode != "no-library":
        lab.adapter.library = cast(
            Any,
            SimpleNamespace(
                content=SimpleNamespace(
                    stacks=(
                        SimpleNamespace(
                            metadata=SimpleNamespace(
                                id="react",
                                detect_packages=("react",),
                                supports={"react": "19.3"},
                            )
                        ),
                    )
                )
            ),
        )
    entry = outside({"known": "react-dom", "existing": "socket.io"}.get(mode, "new-package"))
    entries = [entry, entry] if mode == "duplicate" else [entry]
    if mode == "no-reason":
        entry.pop("reason")
    seen = []

    def action(box):
        try:
            submit(box, "plan", {**PLAN, "outside_library": entries})
        except OutputRejected as error:
            seen.extend((p.path, p.code) for p in error.problems)
            submit(box, "plan", {**PLAN, "outside_library": [outside("new-package")]})
        for name, value in {"plan_md": "Plan", "acceptance": ACCEPTANCE, "requirements": "Feature"}.items():
            submit(box, name, value)

    cli(lab, tmp_path, monkeypatch, action)
    assert lab.run().error_kind is None
    expected = {
        "known": [("outside_library[0].name", "package_known")],
        "existing": [("outside_library[0].name", "package_existing")],
        "duplicate": [("outside_library[1].name", "package_duplicate")],
        "no-reason": [("outside_library[0].reason", "required")],
    }.get(mode, [])
    assert seen == expected
    result = Plan.model_validate_json((item["output"] / file_name("plan")).read_bytes())
    assert result.package_policy == "declared-v1"
    assert len(result.outside_library) == 1
    prompt = lab.options[0]["prompt"](item["data"])
    assert "Existing npm:socket.io" in prompt
    assert ("No pinned Library" in prompt) is (mode == "no-library")
    if mode != "no-library":
        assert "Stack react: react=19.3" in prompt
        assert "Known npm:react-dom 19.3.1" in prompt


@pytest.mark.parametrize(
    ("path", "base", "content", "name", "ecosystem"),
    [
        ("package.json", "{}", '{"dependencies":{"socket.io":"1"}}', "socket.io", "npm"),
        ("package.json", "{}", '{"devDependencies":{"lodash.debounce":"1"}}', "lodash.debounce", "npm"),
        ("requirements-dev.txt", "", "some_package==1\n", "some-package", "pypi"),
        ("pyproject.toml", "", '[dependency-groups]\ndev=["some_package"]', "some-package", "pypi"),
        ("Cargo.toml", "", '[dev-dependencies]\nserde_json="1"', "serde-json", "cargo"),
    ],
)
@pytest.mark.parametrize("declared", [False, True])
def test_cli_implement_packages(
    engine, case, tmp_path, monkeypatch, path, base, content, name, ecosystem, declared
):
    item = case(files={path: base})
    package_plan(item, [outside(name, ecosystem)] if declared else ())
    lab = Harness(engine, item, tmp_path, edit=False)
    seen = []

    def action(box):
        set_file(lab, path, content)
        try:
            submit(box, "handoff", HANDOFF)
        except OutputRejected as error:
            seen.extend((p.path, p.code) for p in error.problems)
            # CLI sửa trong cùng lượt rồi nộp lại.
            set_file(lab, path, base)
            set_file(lab, "src/planner.ts", "fixed\n")
            submit(box, "handoff", HANDOFF)

    cli(lab, tmp_path, monkeypatch, action)
    assert lab.run().error_kind is None
    assert seen == ([] if declared else [(f"{name} in {path}", "package_undeclared")])


@pytest.mark.parametrize(
    "mode",
    ["version", "old-plan", "known", "broken-base", "binary-base", "broken-result", "move", "lockfile"],
)
def test_cli_implement_compatibility(engine, case, tmp_path, monkeypatch, mode):
    base = "{broken" if mode == "broken-base" else '{"dependencies":{"socket.io":"1"}}'
    if mode == "binary-base":
        base = "\0"
    item = case(files={"package.json": base})
    package_plan(item, old=mode == "old-plan")
    lab = Harness(engine, item, tmp_path, edit=False)
    if mode == "known":
        lab.adapter.library = cast(
            Any,
            SimpleNamespace(
                content=SimpleNamespace(
                    stacks=(
                        SimpleNamespace(
                            metadata=SimpleNamespace(
                                id="react",
                                detect_packages=("socket.io",),
                                supports={"react": "19.3"},
                            )
                        ),
                    )
                )
            ),
        )
    seen = []

    def action(box):
        set_file(lab, "src/planner.ts", "changed\n")
        if mode == "move":
            set_file(lab, "package.json", "{}")
            set_file(lab, "src/package.json", '{"devDependencies":{"socket.io":"2"}}')
        elif mode == "lockfile":
            set_file(lab, "package-lock.json", '{"new":"anything"}')
        elif mode == "broken-result":
            set_file(lab, "package.json", "{new-broken")
        elif mode == "old-plan":
            set_file(lab, "package.json", '{"dependencies":{"undeclared":"1"}}')
        elif mode == "known":
            set_file(lab, "src/package.json", '{"dependencies":{"react-dom":"19"}}')
        elif mode == "version":
            set_file(lab, "package.json", '{"devDependencies":{"socket.io":"2"}}')
        try:
            submit(box, "handoff", HANDOFF)
        except OutputRejected as error:
            seen.extend((p.path, p.code) for p in error.problems)
            set_file(lab, "package.json", base)
            submit(box, "handoff", HANDOFF)

    cli(lab, tmp_path, monkeypatch, action)
    assert lab.run().error_kind is None
    assert seen == ([("package.json", "manifest_invalid")] if mode == "broken-result" else [])


@pytest.mark.parametrize("mode", ["collect", "unfinished"])
def test_cli_rechecks_after_submission_and_drops_unfinished(engine, case, tmp_path, monkeypatch, mode):
    item = case()
    package_plan(item)
    lab = Harness(engine, item, tmp_path, edit=False)

    def action(box):
        set_file(lab, "src/planner.ts", "changed\n")
        submit(box, "handoff", HANDOFF)
        set_file(lab, "package.json", '{"dependencies":{"socket.io":"1"}}')

    cli(lab, tmp_path, monkeypatch, action, reason="timeout" if mode == "unfinished" else "exited")
    result = lab.run()
    assert result.error_kind == ("timeout" if mode == "unfinished" else "artifact_invalid")
    if mode == "collect":
        assert result.cause is not None
        assert (result.cause.code, result.cause.items) == (
            "package_undeclared",
            ("socket.io in package.json",),
        )
    assert result.unfinished is None
    assert not tuple(item["output"].iterdir())


@pytest.mark.parametrize("extra", [False, True])
@pytest.mark.parametrize("repair", [False, True])
def test_second_task_compares_request_base(engine, case, tmp_path, monkeypatch, extra, repair):
    item = case()
    package_plan(item, [outside("socket.io")])
    first = apply_patch(
        item["root"], item["data"].base_sha, patch("package.json", '{"dependencies":{"socket.io":"1"}}')
    )
    first = commit_tree(
        item["root"], first, item["data"].base_sha, message="first", at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    from aegisflow.execution import routed_adapter

    monkeypatch.setattr(
        routed_adapter,
        "load_task_source",
        lambda *a, **kw: TaskSource(
            start_sha=item["data"].base_sha if repair else first,
            work_sha=first,
            seed=patch("package.json", '{"dependencies":{"socket.io":"1"}}') if repair else None,
            handoffs={},
            seed_dropped=False,
        ),
    )
    lab = Harness(engine, item, tmp_path, edit=False)
    seen = []

    def action(box):
        set_file(lab, "src/planner.ts", "second\n")
        if extra:
            set_file(lab, "package.json", '{"dependencies":{"socket.io":"2","new":"1"}}')
        try:
            submit(box, "handoff", HANDOFF)
        except OutputRejected as error:
            seen.extend((p.path, p.code) for p in error.problems)
            set_file(lab, "package.json", '{"dependencies":{"socket.io":"2"}}')
            submit(box, "handoff", HANDOFF)

    cli(lab, tmp_path, monkeypatch, action)
    assert lab.run().error_kind is None
    assert seen == ([("new in package.json", "package_undeclared")] if extra else [])


@pytest.mark.parametrize("tampered", [False, True])
def test_acceptance_checks_patch_content_and_binds_proof(engine, case, tmp_path, tampered):
    from aegisflow.api.artifacts import ArtifactScope
    from aegisflow.contracts.artifacts import Plan
    from aegisflow.execution.packages import check_digest, check_outputs
    from aegisflow.library.packages import PackageRejected
    from aegisflow.orchestration.commit import prepare_outputs

    item = case()
    package_plan(item, [outside("socket.io")])
    lab = Harness(engine, item, tmp_path, edit=False)
    workspace = lab.workspace

    def changed(*args, **kwargs):
        snapshot = workspace(*args, **kwargs)
        set_file(lab, "package.json", '{"dependencies":{"socket.io":"1"}}')
        return snapshot

    lab.adapter.workspace = changed
    assert lab.run().error_kind is None
    if tampered:
        target = item["output"] / file_name("diff")
        target.write_bytes(target.read_bytes().replace(b"socket.io", b"other-new"))
    data = item["data"]
    scope = ArtifactScope(
        output_dir=item["output"],
        project_id=data.project_id,
        request_id=data.request_id,
        stage_run_id=data.run_id,
        attempt_id=data.attempt_id,
        task_id=None,
        kind="diff",
        base_sha=data.base_sha,
        head_sha=None,
        snapshot_id=data.snapshot_id,
    )
    prepared = prepare_outputs(
        lab.adapter.store, scope, item["registry"].stages[data.stage_id], data.workflow, item["output"]
    )

    def check():
        return check_outputs(
            engine, lab.adapter.store, data, prepared, tmp_path, clone=item["root"], start_sha=data.base_sha
        )

    if tampered:
        with pytest.raises(PackageRejected, match="package_undeclared") as caught:
            check()
        assert caught.value.paths == ("other-new in package.json",)
    else:
        checked = next(p for p in check() if p.ref.kind == "diff")
        plan = Plan.model_validate_json(data.artifacts["plan"].content)
        assert checked.package_check_digest == check_digest(plan, checked)
        changed_plan = plan.model_copy(update={"version": plan.version + 1})
        assert checked.package_check_digest != check_digest(changed_plan, checked)


def test_package_error_is_in_repair_prompt(engine, case, tmp_path, monkeypatch):
    from aegisflow.execution.adapter import LastError

    item = case()
    package_plan(item)
    item["data"] = item["data"].model_copy(
        update={"last_error": LastError(code="package_undeclared", items=("socket.io in package.json",))}
    )
    lab = Harness(engine, item, tmp_path, edit=False)

    def action(box):
        set_file(lab, "src/planner.ts", "repaired\n")
        submit(box, "handoff", HANDOFF)

    cli(lab, tmp_path, monkeypatch, action)
    assert lab.run().error_kind is None
    text = lab.options[0]["prompt"](item["data"])
    assert "repair/last_error" in text
    assert "package_undeclared" in text and "socket.io in package.json" in text


@pytest.mark.parametrize(
    ("path", "content", "allowed"),
    [
        ("src/package.json", '{"dependencies":{"local":"workspace:*"}}', True),
        ("src/package.json", '{"dependencies":{"local":"link:../../outside"}}', False),
        ("src/Cargo.toml", '[dependencies]\nlocal={path="../lib"}', True),
        ("src/Cargo.toml", '[dependencies]\nlocal={path="../../outside"}', False),
        (
            "src/pyproject.toml",
            '[project]\ndependencies=["local"]\n[tool.uv.sources]\nlocal={workspace=true}',
            True,
        ),
        ("src/pyproject.toml", '[tool.poetry.dependencies]\nlocal={path="../../outside"}', False),
    ],
)
def test_local_packages_through_cli(engine, case, tmp_path, monkeypatch, path, content, allowed):
    item = case()
    package_plan(item)
    lab = Harness(engine, item, tmp_path, edit=False)
    seen = []

    def action(box):
        set_file(lab, path, content)
        try:
            submit(box, "handoff", HANDOFF)
        except OutputRejected as error:
            seen.extend((p.path, p.code) for p in error.problems)
            (lab.copies[item["data"].attempt_id] / path).unlink()
            set_file(lab, "src/planner.ts", "fixed\n")
            submit(box, "handoff", HANDOFF)

    cli(lab, tmp_path, monkeypatch, action)
    assert lab.run().error_kind is None
    assert seen == ([] if allowed else [(f"local in {path}", "package_undeclared")])
