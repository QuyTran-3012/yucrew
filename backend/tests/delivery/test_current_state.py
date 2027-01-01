from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError

from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.db import tables as t
from aegisflow.delivery.candidate import DeliveryRejected
from aegisflow.execution.task_source import load_candidate
from tests.orchestration.conftest import manager_fix_off  # noqa: F401
from tests.orchestration.test_routed_adapter import HANDOFF, PLAN

ARCHITECTURE = "docs/architecture/current-state.md"
DESIGN = "docs/design-system.md"


def create(lab, **payload):
    return lab.client.post(
        f"/api/v1/projects/{lab.project}/requests/current-state",
        json=payload,
        headers=lab.signed_in | {"Idempotency-Key": uuid4().hex},
    )


def request_row(lab):
    with lab.engine.connect() as conn:
        return conn.execute(select(t.request).where(t.request.c.project_id == lab.project)).one()


def configure(lab, mutate=lambda data, work: None):
    task = dict(PLAN["tasks"][0], key="TASK-001", allowed_files=["**/*"], depends_on=[])
    lab.script["plan"] = lambda data, work: dict(tasks=[task], required_suites=["node-test"])

    def handoff(data, work):
        for path in (ARCHITECTURE, DESIGN):
            target = work / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"# Hiện trạng\n\nMã đang dùng [src/list-notes.mjs:1@{lab.base}]\n")
        mutate(data, work)
        return HANDOFF

    lab.script["handoff"] = handoff


def accepted(lab, request):
    with lab.engine.connect() as conn:
        return conn.execute(
            select(t.artifact).where(t.artifact.c.request_id == request, t.artifact.c.kind == "diff")
        ).all()


def reject(lab, row):
    from aegisflow.orchestration.execute import run_stage
    from aegisflow.orchestration.policy import EnginePolicy
    from tests.orchestration.conftest import REGISTRY

    for _ in range(12):
        row = lab.resume(row)
        if row.status == "blocked":
            return row
        # Mô phỏng hết thời gian backoff, giữ nguyên số lượt và cửa từ chối thật.
        with lab.engine.begin() as conn:
            conn.execute(
                update(t.stage_run).where(t.stage_run.c.request_id == row.id).values(not_before=None)
            )
            queued = conn.scalars(
                select(t.stage_run.c.id).where(
                    t.stage_run.c.request_id == row.id, t.stage_run.c.status == "queued"
                )
            ).all()
        for run in queued:
            run_stage(
                lab.engine, lab.store, lab.adapter, REGISTRY, EnginePolicy(), lab.project, run, "test-worker"
            )
    with lab.engine.connect() as conn:
        states = conn.execute(
            select(t.stage_run.c.stage_id, t.stage_run.c.status, t.stage_run.c.reason).where(
                t.stage_run.c.request_id == row.id
            )
        ).all()
    raise AssertionError(("request_did_not_block", row.status, row.blocked_reason, states))


@pytest.mark.parametrize("attack", ["third", "rename", "delete", "symlink"])
def test_real_request_broad_plan_cannot_widen_ceiling(small_lab, attack):
    lab = small_lab

    def mutate(data, work):
        if attack == "third":
            (work / "third.md").write_text("third")
        elif attack == "rename":
            (work / "src/list-notes.mjs").rename(work / "renamed.mjs")
        elif attack == "delete":
            (work / "src/list-notes.mjs").unlink()
        else:
            (work / DESIGN).unlink()
            (work / DESIGN).symlink_to("../README.md")

    configure(lab, mutate)
    assert create(lab).status_code == 201
    row = request_row(lab)
    assert row.current_state_ceiling == {
        "base_sha": lab.base,
        "targets": {"write": [ARCHITECTURE, DESIGN], "existing": [], "code": None},
    }
    result = reject(lab, row)
    assert result.status == "blocked"
    assert not accepted(lab, row.id)
    with lab.engine.connect() as conn:
        assert conn.scalar(select(t.plan.c.payload).where(t.plan.c.request_id == row.id))["tasks"][0][
            "allowed_files"
        ] == ["**/*"]
        assert conn.scalar(
            select(t.attempt.c.error_kind)
            .where(t.attempt.c.request_id == row.id, t.attempt.c.error_kind.is_not(None))
            .limit(1)
        ) == ("crash" if attack == "symlink" else "artifact_invalid")
    assert not lab.pushes


@pytest.mark.parametrize(
    "text",
    [
        "Nhận định không có dẫn chứng.",
        "Sai file [missing.py:1]",
        "Sai dòng [src/list-notes.mjs:99999]",
        "Sai commit [src/list-notes.mjs:1@" + "f" * 40 + "]",
        "## Same behavior in several ways\n- Một cách [src/list-notes.mjs:1]",
    ],
)
def test_real_result_checks_citations_and_variants(small_lab, text):
    lab = small_lab
    configure(lab, lambda data, work: (work / DESIGN).write_text(text))
    assert create(lab).status_code == 201
    row = reject(lab, request_row(lab))
    assert row.status == "blocked"
    assert not accepted(lab, row.id)


def test_real_request_accepts_documents_and_rechecks_checkpoint(small_lab):
    lab = small_lab
    configure(lab)
    assert create(lab).status_code == 201
    row = lab.resume(request_row(lab), until=lambda row: row.head_sha is not None)
    assert accepted(lab, row.id)
    data = next(data for data, _ in lab.prompts if data.task_key == "TASK-001")
    candidate = load_candidate(lab.engine, lab.store, clone=lab.clone, stage_input=data)
    assert set(candidate.changed_files) == {ARCHITECTURE, DESIGN}
    # Lưu một diff bị bỏ qua cửa nhận để chứng minh ghép checkpoint tự kiểm lại.
    from aegisflow.delivery.git import run_git

    def patch(name, text):
        lines = text.splitlines()
        return (
            f"diff --git a/{name} b/{name}\nnew file mode 100644\n"
            f"--- /dev/null\n+++ b/{name}\n@@ -0,0 +1,{len(lines)} @@\n"
            + "".join("+" + line + "\n" for line in lines)
        ).encode()

    source = run_git(lab.clone, "show", f"{lab.base}:src/list-notes.mjs")
    lines = source.splitlines(keepends=True)
    delete = (
        b"diff --git a/src/list-notes.mjs b/src/list-notes.mjs\ndeleted file mode 100644\n"
        b"--- a/src/list-notes.mjs\n+++ /dev/null\n"
        + f"@@ -1,{len(lines)} +0,0 @@\n".encode()
        + b"".join(b"-" + line for line in lines)
    )
    attacks = (
        (patch("third.md", "outside"), "out_of_scope"),
        (delete, "deletion"),
        (delete + patch("renamed.mjs", source.decode().rstrip()), "out_of_scope"),
        (patch(DESIGN, "../README.md").replace(b"100644", b"120000"), "scope_violation"),
        (patch(DESIGN, "Sai file [missing.py:1]"), "citation_path_missing"),
        (patch(DESIGN, "Sai dòng [src/list-notes.mjs:99999]"), "citation_line_out_of_range"),
        (patch(DESIGN, "Sai commit [src/list-notes.mjs:1@" + "f" * 40 + "]"), "citation_commit_mismatch"),
        (
            patch(DESIGN, "## Same behavior in several ways\n- Một cách [src/list-notes.mjs:1]"),
            "variant_incomplete",
        ),
    )
    for content, code in attacks:
        digest = lab.store.write(content)
        with lab.engine.begin() as conn:
            conn.execute(
                update(t.artifact)
                .where(t.artifact.c.request_id == row.id, t.artifact.c.kind == "diff")
                .values(sha256=digest, blob_sha256=digest)
            )
        try:
            load_candidate(lab.engine, lab.store, clone=lab.clone, stage_input=data)
        except (ArtifactError, DeliveryRejected) as error:
            assert error.code == code
        else:
            raise AssertionError(f"checkpoint_accepted:{code}")


@pytest.mark.parametrize("overwrite", [False, True])
def test_existing_equivalent_is_unchanged_and_ceiling_is_immutable(small_lab, overwrite):
    lab = small_lab
    # Dựng commit có tài liệu tương đương trước khi máy chủ chọn đích ghi.
    from aegisflow.delivery.git import apply_patch, commit_tree
    from tests.delivery.test_checkpoints import patch

    existing = "docs/architecture.md"
    content = "Existing architecture\n"
    tree = apply_patch(lab.clone, lab.base, patch(existing, content.rstrip()))
    from datetime import UTC, datetime

    lab.base = commit_tree(lab.clone, tree, lab.base, message="existing", at=datetime.now(UTC))
    with lab.engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == lab.repository)
            .values(remote_sha=lab.base)
        )

    def mutate(data, work):
        (work / ARCHITECTURE).unlink()
        if overwrite:
            (work / existing).write_text("Overwrite [src/list-notes.mjs:1]")

    configure(lab, mutate)
    assert create(lab).status_code == 201
    row = request_row(lab)
    assert row.current_state_ceiling["targets"]["write"] == [DESIGN]
    assert row.current_state_ceiling["targets"]["existing"] == [existing]
    with pytest.raises(DBAPIError, match="current_state_ceiling_immutable"), lab.engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == row.id).values(current_state_ceiling=None))
    from aegisflow.delivery.git import run_git

    if overwrite:
        row = reject(lab, row)
        assert row.status == "blocked"
        assert not accepted(lab, row.id)
        assert row.head_sha is None
        head = row.base_sha
    else:
        row = lab.resume(row, until=lambda row: row.head_sha is not None)
        assert accepted(lab, row.id)
        head = row.head_sha
    assert run_git(lab.clone, "show", f"{head}:{existing}") == content.encode()


def test_ai_cannot_supply_a_ceiling(small_lab):
    assert create(small_lab, current_state_ceiling={"targets": {"write": ["**/*"]}}).status_code == 422


def test_current_state_creation_is_project_scoped_and_idempotent(small_lab, make_project):
    lab = small_lab
    key = uuid4().hex
    headers = lab.signed_in | {"Idempotency-Key": key}
    path = f"/api/v1/projects/{lab.project}/requests/current-state"
    first = lab.client.post(path, json={}, headers=headers)
    second = lab.client.post(path, json={}, headers=headers)
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    assert request_row(lab).key == "REQ-001"
    foreign = make_project("foreign")
    assert (
        lab.client.post(
            f"/api/v1/projects/{foreign}/requests/current-state", json={}, headers=headers
        ).status_code
        == 404
    )


def test_current_state_refuses_when_both_documents_already_exist(small_lab):
    from datetime import UTC, datetime

    from aegisflow.delivery.git import apply_patch, commit_tree
    from tests.delivery.test_checkpoints import patch

    lab = small_lab
    tree = apply_patch(lab.clone, lab.base, patch(ARCHITECTURE, "old") + patch(DESIGN, "old"))
    base = commit_tree(lab.clone, tree, lab.base, message="existing", at=datetime.now(UTC))
    with lab.engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == lab.repository)
            .values(remote_sha=base)
        )
    response = create(lab)
    assert response.status_code == 422
    assert response.json()["reasons"] == ["documents_exist"]
    with lab.engine.connect() as conn:
        assert conn.execute(select(t.request).where(t.request.c.project_id == lab.project)).first() is None


def test_acceptance_requires_server_check_receipt(small_lab, monkeypatch):
    from aegisflow.execution import current_state

    lab = small_lab
    configure(lab)
    monkeypatch.setattr(
        current_state, "check_outputs", lambda engine, store, data, outputs, data_dir: outputs
    )
    assert create(lab).status_code == 201
    row = reject(lab, request_row(lab))
    assert row.status == "blocked"
    assert not accepted(lab, row.id)
    assert row.head_sha is None


def test_current_state_does_not_compose_checkpoints_on_a_different_commit(small_lab, monkeypatch):
    from aegisflow.orchestration import base_cycle
    from tests.delivery.test_base_follow import cycle, push

    lab = small_lab
    configure(lab)
    assert create(lab).status_code == 201
    row = request_row(lab)
    lab.github.intent.branch = "aegisflow/" + row.key
    row = lab.resume(row)
    assert row.status == "pr_open"
    push(lab, "unrelated.md", "changed\n")

    def unexpected(*args, **kwargs):
        raise AssertionError("must_not_rebase_current_state_checkpoints")

    monkeypatch.setattr(base_cycle, "assess_base", unexpected)
    assert cycle(lab, [100])()
    current = request_row(lab)
    assert current.status == "blocked"
    assert current.blocked_reason == "stale_revision"
    assert current.base_sha == lab.base
    assert current.current_state_ceiling == row.current_state_ceiling
