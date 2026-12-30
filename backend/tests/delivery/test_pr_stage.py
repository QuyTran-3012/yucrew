import pytest

from aegisflow.contracts.entities import ErrorKind
from aegisflow.execution.adapter import StageInput
from tests.delivery.test_draft_pr import delivery as draft_delivery  # noqa: F401
from tests.delivery.test_repositories import git


def test_missing_binding_is_auth_without_external_calls(engine, make_project, make_request, tmp_path):
    from aegisflow.execution.pr_stage import run_open_pr

    project = make_project("pr-stage")
    request = make_request(project, status="running")
    stage_input = StageInput(
        project_id=project,
        request_id=request,
        request_key="REQ-001",
        title="Test",
        description=None,
        workflow="feature",
        touches_ui=False,
        touches_backend=False,
        stage_id="test",
        task_key=None,
        run_id="run",
        attempt_id="attempt",
        generation=1,
        plan_version=1,
        base_sha="a" * 40,
        head_sha="b" * 40,
        snapshot_id="snapshot",
        artifacts={},
    )

    def forbidden(_):
        raise AssertionError("external call")

    result = run_open_pr(
        engine,
        data_dir=tmp_path,
        clone=tmp_path,
        stage_input=stage_input,
        output_dir=tmp_path,
        transport_for=forbidden,
        github_for=forbidden,
        stop=lambda: False,
    )
    assert result.error_kind == ErrorKind.AUTH
    assert result.model_called is False


@pytest.fixture
def pr_case(engine, draft_delivery, tmp_path, monkeypatch):  # noqa: F811
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from sqlalchemy import insert, select, update

    from aegisflow.contracts.base import canonical_json
    from aegisflow.db import tables as t
    from aegisflow.delivery.credentials import credential_ref, save_token
    from aegisflow.execution.adapter import StageArtifact
    from aegisflow.execution.pr_stage import run_open_pr
    from aegisflow.orchestration.registry import load_registry
    from tests.api.conftest import artifact_row
    from tests.delivery.test_pr_text import inputs

    intent, clone, _, transport, github, calls, _ = draft_delivery
    acceptance, evidence, verify, security = inputs()
    evidence = evidence.model_copy(update={"base_sha": intent.base_sha, "head_sha": intent.head_sha})
    verify = verify.model_copy(update={"head_sha": intent.head_sha})
    with engine.begin() as conn:
        binding = conn.execute(
            select(t.repository_binding).where(t.repository_binding.c.id == intent.repository_id)
        ).one()
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == intent.repository_id)
            .values(identity="https://github.com/example/repo", github_repo_id=42)
        )
        conn.execute(
            update(t.request)
            .where(t.request.c.id == intent.request_id)
            .values(key="REQ-001", head_sha=intent.head_sha)
        )
        registry = load_registry(__import__("pathlib").Path(__file__).resolve().parents[3])
        stage_id = next(
            key for key, value in registry.stages.items() if any(o.name == "pr" for o in value.outputs)
        )
        conn.execute(
            insert(t.stage_run).values(
                project_id=intent.project_id,
                request_id=intent.request_id,
                id="pr-run",
                stage_id=stage_id,
                scope="request",
                revision=1,
                status="running",
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=intent.project_id,
                request_id=intent.request_id,
                stage_run_id="pr-run",
                id="pr-attempt",
                generation=1,
                policy_epoch=0,
                holds_write=True,
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
        for kind, value in [("acceptance", acceptance), ("verify", verify), ("security", security)]:
            row = artifact_row(
                intent.project_id,
                intent.request_id,
                "pr-run",
                "pr-attempt",
                kind,
                id=kind,
                content=value.model_dump(mode="json"),
            )
            conn.execute(insert(t.artifact).values(**row))
    save_token(tmp_path, credential_ref(intent.project_id, binding.profile_ref), "ghs_" + "x" * 30)
    monkeypatch.setattr(
        "aegisflow.execution.pr_stage.load_candidate",
        lambda *args, **kwargs: SimpleNamespace(head_sha=intent.head_sha),
    )

    def artifact(id_, value):
        return StageArtifact(id=id_, sha256="a" * 64, content=canonical_json(value.model_dump(mode="json")))

    stage = StageInput(
        project_id=intent.project_id,
        request_id=intent.request_id,
        request_key="REQ-001",
        title="Request",
        description=None,
        workflow="feature",
        touches_ui=False,
        touches_backend=False,
        stage_id=stage_id,
        task_key=None,
        run_id="pr-run",
        attempt_id="pr-attempt",
        generation=1,
        plan_version=1,
        base_sha=intent.base_sha,
        head_sha=intent.head_sha,
        snapshot_id="snapshot",
        artifacts={name: artifact(name, evidence) for name in registry.stages[stage_id].inputs},
    )

    def run(stage_value=stage):
        return run_open_pr(
            engine,
            data_dir=tmp_path,
            clone=clone,
            stage_input=stage_value,
            output_dir=tmp_path,
            transport_for=lambda _: transport,
            github_for=lambda _: github,
            stop=lambda: False,
        )

    return intent, clone, transport, github, calls, stage, run, evidence, artifact


def test_pr_stage_creates_one_draft_and_returns_reference(pr_case, tmp_path):
    from aegisflow.contracts.artifacts import PullRequestRef

    _, _, _, github, calls, stage, run, evidence, _ = pr_case
    missing = stage.model_copy(update={"artifacts": {}})
    assert run(missing).error_kind == ErrorKind.ARTIFACT_INVALID
    assert len(calls) == github.creates == 0
    assert run().error_kind is None
    first = PullRequestRef.model_validate_json((tmp_path / "pr.json").read_bytes())
    assert run().error_kind is None
    second = PullRequestRef.model_validate_json((tmp_path / "pr.json").read_bytes())
    assert (
        first == second
        and first.number == 1
        and first.evidence_digest == stage.artifacts["evidence"].sha256 != evidence.digest
    )
    assert len(calls) == github.creates == len(github.pulls) == 1
    stale = stage.model_copy(update={"head_sha": "f" * 40})
    assert run(stale).error_kind == ErrorKind.STALE_REVISION
    assert len(calls) == github.creates == len(github.pulls) == 1


@pytest.mark.parametrize("case", ["archived", "status", "github_id", "push", "open_pr"])
def test_binding_denied_without_remote_calls(pr_case, engine, monkeypatch, case):
    from datetime import UTC, datetime

    from sqlalchemy import update

    from aegisflow.db import tables as t

    intent, _, transport, github, calls, _, run, _, _ = pr_case
    remote_calls, github_calls = [], []
    monkeypatch.setattr(transport, "ls_remote", lambda *a, **k: remote_calls.append(1))
    monkeypatch.setattr(github, "repository", lambda *a, **k: github_calls.append(1))
    changes = {
        "archived": {"archived_at": datetime.now(UTC)},
        "status": {"status": "checking"},
        "github_id": {"github_repo_id": None},
        "push": {"permissions": {"can_read": True, "can_push": False, "can_open_pr": True}},
        "open_pr": {"permissions": {"can_read": True, "can_push": True, "can_open_pr": False}},
    }
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == intent.repository_id)
            .values(**changes[case])
        )
    assert run().error_kind == ErrorKind.AUTH
    assert len(remote_calls) == len(github_calls) == len(calls) == github.creates == 0


@pytest.mark.parametrize(
    "case", ["evidence_head", "verify_head", "evidence_base", "missing_commit", "parent"]
)
def test_stale_inputs_stop_before_remote_calls(pr_case, engine, monkeypatch, case):
    from sqlalchemy import update

    from aegisflow.db import tables as t

    intent, _, transport, github, calls, stage, run, evidence, artifact = pr_case
    remote_calls, github_calls = [], []
    monkeypatch.setattr(transport, "ls_remote", lambda *a, **k: remote_calls.append(1))
    monkeypatch.setattr(github, "repository", lambda *a, **k: github_calls.append(1))
    if case in ("evidence_head", "evidence_base"):
        key = "head_sha" if case == "evidence_head" else "base_sha"
        changed = evidence.model_copy(update={key: "f" * 40})
        stage = stage.model_copy(
            update={"artifacts": {**stage.artifacts, "evidence": artifact("evidence", changed)}}
        )
    elif case == "verify_head":
        with engine.begin() as conn:
            row = conn.execute(t.artifact.select().where(t.artifact.c.id == "verify")).one()
            conn.execute(
                update(t.artifact)
                .where(t.artifact.c.id == "verify")
                .values(content={**row.content, "head_sha": "f" * 40})
            )
    else:
        head = "f" * 40 if case == "missing_commit" else intent.base_sha
        changed = evidence.model_copy(update={"head_sha": head})
        stage = stage.model_copy(
            update={
                "head_sha": head,
                "artifacts": {**stage.artifacts, "evidence": artifact("evidence", changed)},
            }
        )
        with engine.begin() as conn:
            row = conn.execute(t.artifact.select().where(t.artifact.c.id == "verify")).one()
            conn.execute(
                update(t.artifact)
                .where(t.artifact.c.id == "verify")
                .values(content={**row.content, "head_sha": head})
            )
    result = run(stage)
    assert (result.error_kind, result.block_reason) == (ErrorKind.STALE_REVISION, None)
    assert len(remote_calls) == len(github_calls) == len(calls) == github.creates == 0


@pytest.mark.parametrize("change", [None, "epoch", "status", "archived_at"])
def test_moved_base_is_stored_only_in_the_same_binding(pr_case, engine, monkeypatch, change):
    from datetime import UTC, datetime

    from sqlalchemy import select, update

    from aegisflow.db import tables as t

    intent, _, transport, _, calls, _, run, _, _ = pr_case
    binding = t.repository_binding
    fetch, tips = transport.fetch, []

    def fetched(*args):
        tips.append(fetch(*args))
        values = {"epoch": binding.c.epoch + 1, "status": "checking", "archived_at": datetime.now(UTC)}
        if change is not None:
            with engine.begin() as conn:
                conn.execute(
                    update(binding)
                    .where(binding.c.id == intent.repository_id)
                    .values({change: values[change]})
                )
        return tips[0]

    monkeypatch.setattr(transport, "fetch", fetched)
    git(transport.url_for(None), "update-ref", "refs/heads/main", intent.head_sha)
    result = run()
    with engine.connect() as conn:
        stored = conn.scalar(select(binding.c.remote_sha).where(binding.c.id == intent.repository_id))
    assert tips == [intent.head_sha] and not calls
    assert result.error_kind == ErrorKind.STALE_REVISION
    assert result.block_reason == ("base_moved_before_push" if change is None else None)
    assert (stored == intent.head_sha) == (change is None)


def test_delivery_error_codes_map_to_stage_results():
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.delivery.draft_pr import DeliveryStopped, DeliveryUnknown
    from aegisflow.execution.pr_stage import delivery_error_kind

    for error, expected in (
        (DeliveryStopped("stale_revision"), ErrorKind.STALE_REVISION),
        (DeliveryStopped("auth_failed"), ErrorKind.AUTH),
        (DeliveryUnknown("repository_busy"), ErrorKind.TIMEOUT),
        (DeliveryUnknown("rate_limited"), ErrorKind.TIMEOUT),
        (DeliveryStopped("remote_moved"), ErrorKind.RECONCILIATION_REQUIRED),
        (DeliveryUnknown("unknown_outcome"), ErrorKind.RECONCILIATION_REQUIRED),
    ):
        assert delivery_error_kind(error) == expected
