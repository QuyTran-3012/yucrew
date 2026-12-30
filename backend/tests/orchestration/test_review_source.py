from pathlib import Path

import pytest
from sqlalchemy import delete, update

from aegisflow.api.artifacts import ArtifactScope, prepare
from aegisflow.contracts.artifacts import Evidence
from aegisflow.db import tables as t
from aegisflow.delivery.candidate import DeliveryRejected
from aegisflow.execution import review_source
from aegisflow.execution.adapter import StageResult
from aegisflow.execution.review_source import load_review_source
from aegisflow.execution.routed_adapter import RoutedAdapter
from aegisflow.orchestration import commit
from aegisflow.runtime.sandbox import Grant
from aegisflow.settings import Settings
from tests.context.test_resolver import _config_and_registry
from tests.orchestration.review_fixtures import build_review_case


@pytest.fixture
def review_case(engine, make_project, make_request, tmp_path):
    return build_review_case(engine, make_project, make_request, tmp_path)


def test_load_review_source_uses_candidate_and_current_handoffs(review_case):
    result = load_review_source(
        review_case.engine, review_case.store, clone=review_case.repo, stage_input=review_case.data
    )
    assert result.head_sha == review_case.head
    assert result.diff == review_source.diff_trees(review_case.repo, review_case.base, review_case.head)
    assert dict(result.handoffs) == review_case.handoffs
    assert "delete-me.txt" in result.changed_files
    with pytest.raises(DeliveryRejected, match="handoff_missing"):
        with review_case.engine.begin() as conn:
            conn.execute(
                delete(t.artifact).where(
                    t.artifact.c.kind == "handoff", t.artifact.c.task_id == review_case.task_ids["TASK-001"]
                )
            )
        load_review_source(
            review_case.engine, review_case.store, clone=review_case.repo, stage_input=review_case.data
        )


def test_load_review_source_rejects_older_request_head(review_case):
    with review_case.engine.begin() as conn:
        conn.execute(
            update(t.request)
            .where(t.request.c.id == review_case.data.request_id)
            .values(head_sha=review_case.base)
        )
    with pytest.raises(DeliveryRejected, match="stale_candidate"):
        load_review_source(
            review_case.engine, review_case.store, clone=review_case.repo, stage_input=review_case.data
        )


def test_review_criteria_equal_sealed_evidence(review_case, tmp_path):
    source = load_review_source(
        review_case.engine, review_case.store, clone=review_case.repo, stage_input=review_case.data
    )
    output = tmp_path / "review"
    output.mkdir()
    (output / "review.json").write_bytes(b'{"verdict":"approve","must_fix":[],"follow_up":[]}')
    prepared = prepare(
        review_case.store,
        ArtifactScope(
            output_dir=output,
            project_id=review_case.data.project_id,
            request_id=review_case.data.request_id,
            stage_run_id=review_case.data.run_id,
            attempt_id=review_case.data.attempt_id,
            task_id=None,
            kind="review",
            base_sha=review_case.base,
            head_sha=review_case.head,
            snapshot_id="snapshot",
        ),
        Path("review.json"),
        "worker",
    )
    with review_case.engine.connect() as conn:
        request = conn.execute(t.request.select().where(t.request.c.id == review_case.data.request_id)).one()
        evidence = commit.seal_evidence(
            conn,
            review_case.store,
            ArtifactScope(
                output_dir=output,
                project_id=review_case.data.project_id,
                request_id=review_case.data.request_id,
                stage_run_id=review_case.data.run_id,
                attempt_id=review_case.data.attempt_id,
                task_id=None,
                kind="evidence",
                base_sha=review_case.base,
                head_sha=review_case.head,
                snapshot_id="snapshot",
            ),
            request,
            (prepared,),
        )
    assert source.criteria == Evidence.model_validate(evidence.content).criteria


def test_review_source_releases_db_connection_before_git_and_blob(review_case, monkeypatch):
    baseline = review_case.engine.pool.checkedout()
    original_git, original_open = review_source.diff_trees, review_case.store.open

    def checked_git(*args, **kwargs):
        assert review_case.engine.pool.checkedout() == baseline
        return original_git(*args, **kwargs)

    def checked_open(*args, **kwargs):
        assert review_case.engine.pool.checkedout() == baseline
        return original_open(*args, **kwargs)

    monkeypatch.setattr(review_source, "diff_trees", checked_git)
    monkeypatch.setattr(review_case.store, "open", checked_open)
    load_review_source(
        review_case.engine, review_case.store, clone=review_case.repo, stage_input=review_case.data
    )


class StubAdapter:
    def __init__(self, operation):
        self.operation = operation

    def run(self, stage_input, output_dir, stop):
        return self.operation(stage_input, output_dir, stop)


def test_routed_review_uses_candidate_read_only_prompt(review_case, bind_repository, tmp_path):
    bind_repository(review_case.data.project_id, clone_path=str(review_case.repo))
    registry, config = _config_and_registry()
    captured = {}

    def build(**options):
        captured.update(options)

        def run(data, output, stop):
            captured["prompt_text"] = options["prompt"](data)
            grant = Grant(
                install_id="test",
                attempt_id=data.attempt_id,
                request_id=data.request_id,
                generation=data.generation,
                policy_epoch=data.policy_epoch,
                writable=options["allow_write"],
            )
            captured["snapshot"] = options["workspace"](data, grant)
            return StageResult(model_called=True)

        return StubAdapter(run)

    settings = Settings(
        database_url="postgresql://unused", data_dir=tmp_path, execution="claude", claude_account="fake"
    )
    adapter = RoutedAdapter(
        review_case.engine,
        settings,
        registry,
        config,
        store=review_case.store,
        fake=StubAdapter(lambda *_: StageResult(model_called=False)),
        build=build,
        certified=frozenset({("claude", "read")}),
    )
    result = adapter.run(review_case.data, tmp_path / "out", lambda: False)
    assert result.error_kind is None
    assert captured["allow_write"] is False
    prompt = captured["prompt_text"]
    assert "TASK-001" in prompt and "TASK-002" in prompt and "candidate" in prompt
    rules = prompt.split("diff --git", 1)[0]
    assert "base rule" in rules
    assert "task one rule" not in rules
