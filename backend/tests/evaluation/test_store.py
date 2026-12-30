import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
import yaml
from alembic import command
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import IntegrityError

from aegisflow.db import tables as t
from aegisflow.db.migrate import alembic_config
from aegisflow.evaluation import store
from aegisflow.evaluation.cases import CaseError, load_cases, register_case
from tests.evaluation import support as s


@pytest.fixture
def root(tmp_path):
    return s.corpus(tmp_path)


def test_old_head_blocks_a_score_of_98(engine, db, root):
    case = s.case_of(root)
    assert s.import_runs(engine, root, s.scored(case, s.subject(), stale=True)) == (1, 0)
    row = db.execute(select(t.evaluation_run)).one()
    assert (row.verdict, row.scorecard["lower"], row.scorecard["upper"]) == ("blocked", "98", "100")
    assert row.scorecard["blocking_facts"] == ["stale_head"]
    assert (row.case_digest, row.subject_version) == (case.digest, s.subject().version)
    assert row.subject == s.subject().model_dump(mode="json")


def test_same_input_twice_changes_nothing(engine, db, root):
    run = s.scored(s.case_of(root), s.subject())
    assert s.import_runs(engine, root, run) == (1, 0)
    assert s.import_runs(engine, root, run) == (0, 1)
    assert s.import_release(engine, root) == (2, 0)
    assert s.import_release(engine, root) == (0, 2)
    assert (s.count(engine, t.evaluation_run), s.count(engine, t.evaluation_receipt)) == (1, 2)
    assert s.count(engine, t.audit_log) == 2


def test_two_imports_at_once_store_one_row(engine, db, root):
    from aegisflow.evaluation import import_command

    path = root / "results.json"
    path.write_text(json.dumps({"runs": [s.scored(s.case_of(root), s.subject())]}))
    batch = import_command.Batch(runs=import_command.score_runs(path, root, s.REGISTRY))
    barrier = threading.Barrier(2, timeout=10)

    def save(_):
        barrier.wait()
        return import_command.save(engine, batch)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(save, range(2), timeout=20)) == [(0, 1), (1, 0)]
    assert s.count(engine, t.evaluation_run) == 1


def _change_oracle(root, case, *, index: bool) -> None:
    path = root / "evals/oracles" / case.case.id / f"{case.case.version}.yaml"
    path.write_text(yaml.safe_dump({"outcome": "rejected", "code": "other", "place": "other"}))
    if index:
        digest = register_case(root, case.case.id, case.case.version).digest
        file = root / "evals/index.yaml"
        data = yaml.safe_load(file.read_text())
        for entry in data["cases"]:
            if (entry["id"], entry["version"]) == (case.case.id, case.case.version):
                entry["digest"] = digest
        file.write_text(yaml.safe_dump(data))


def test_changed_oracle_under_the_same_version_is_refused(engine, db, root):
    case = s.case_of(root)
    s.import_runs(engine, root, s.scored(case, s.subject()))
    _change_oracle(root, case, index=False)
    with pytest.raises(CaseError, match="invalid_index"):
        s.import_runs(engine, root, s.scored(case, s.subject("b")))
    # Sửa cả index để che thay đổi: kết quả đã lưu vẫn giữ digest cũ và chặn lượt nhập.
    _change_oracle(root, case, index=True)
    changed = register_case(root, case.case.id, case.case.version)
    assert changed.digest != case.digest
    with pytest.raises(store.StoreError, match="case_changed"):
        s.import_runs(engine, root, s.scored(changed, s.subject("b")))
    assert db.scalars(select(t.evaluation_run.c.case_digest)).all() == [case.digest]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"case_version": "99"}, "unknown_case"),
        ({"case_digest": "e" * 64}, "case_changed"),
        ({"workflow": "nope"}, "unknown_workflow"),
        ({"rubric_version": "../x"}, "unknown_rubric"),
        ({"when": s.NOW + timedelta(days=36500)}, "time_in_future"),
        ({"origin": {"project_id": "p", "request_id": "r", "attempt_id": "attempt"}}, "unknown_attempt"),
        ({"origin": {"project_id": "p", "request_id": "r", "attempt_id": "x"}}, "attempt_mismatch"),
    ],
)
def test_refused_run_stores_nothing(engine, db, root, change, code):
    good = s.scored(s.case_of(root), s.subject())
    with pytest.raises(store.StoreError, match=code):
        s.import_runs(engine, root, good, s.scored(s.case_of(root), s.subject("b"), **change))
    assert s.count(engine, t.evaluation_run) == 0


def test_run_must_match_the_version_its_attempt_pinned(engine, db, root, run_seed):
    project, request, run = run_seed()
    with engine.begin() as conn:
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                request_id=request,
                stage_run_id=run,
                id="attempt",
                generation=1,
                policy_epoch=0,
                subject_version=s.subject().version,
            )
        )
    origin = {"project_id": project, "request_id": request, "attempt_id": "attempt"}
    with pytest.raises(store.StoreError, match="subject_mismatch"):
        s.import_runs(engine, root, s.scored(s.case_of(root), s.subject("b"), origin=origin))
    assert s.import_runs(engine, root, s.scored(s.case_of(root), s.subject(), origin=origin)) == (1, 0)
    row = db.execute(select(t.evaluation_run)).one()
    assert (row.project_id, row.request_id, row.attempt_id) == (project, request, "attempt")


def test_correction_is_a_new_row_and_the_newest_measurement_wins(engine, db, root):
    case = s.case_of(root)
    later = s.scored(case, s.subject(), tokens=5, when=s.NOW + timedelta(hours=1))
    s.import_runs(engine, root, later)
    s.import_runs(engine, root, s.scored(case, s.subject(), tokens=9))
    assert s.count(engine, t.evaluation_run) == 2
    (row,) = store.latest_runs(db)
    assert row.scorecard["tokens"] == 5


@pytest.mark.parametrize("table", [t.evaluation_run, t.evaluation_receipt, t.evaluation_version])
def test_rows_cannot_be_changed_or_deleted(engine, db, root, owner, table):
    s.import_runs(engine, root, s.scored(s.case_of(root), s.subject()))
    s.import_release(engine, root)
    with engine.begin() as conn:
        conn.execute(
            insert(t.evaluation_version).values(
                scope="global",
                revision=1,
                subject_version="a" * 64,
                subject={},
                action="activate",
                profile="linux",
                reason="x",
                actor_id=owner,
                command_key="k",
            )
        )
    before = db.execute(select(table)).all()
    assert before
    db.rollback()
    for statement in (update(table).values(created_at=func.now()), delete(table)):
        with pytest.raises(IntegrityError, match="evaluation_immutable"):
            with engine.begin() as conn:
                conn.execute(statement)
    assert db.execute(select(table)).all() == before


def test_attempt_version_cannot_be_rewritten(engine, db, run_seed):
    project, request, run = run_seed()
    with engine.begin() as conn:
        conn.execute(
            insert(t.attempt).values(
                project_id=project, request_id=request, stage_run_id=run, id="a", generation=1, policy_epoch=0
            )
        )
        conn.execute(update(t.attempt).values(heartbeat_at=func.now()))
    with pytest.raises(IntegrityError, match="attempt_subject_immutable"):
        with engine.begin() as conn:
            conn.execute(update(t.attempt).values(subject_version="a" * 64))


def test_migration_down_and_up_keeps_older_data(engine, db, root, run_seed):
    project, request, run = run_seed()
    s.import_runs(engine, root, s.scored(s.case_of(root), s.subject()))
    with engine.begin() as conn:
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                request_id=request,
                stage_run_id=run,
                id="a",
                generation=1,
                policy_epoch=0,
                subject_version="a" * 64,
            )
        )
    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0014_bootstrap_link")
        assert conn.scalar(text("SELECT to_regclass('evaluation_run')")) is None
        assert conn.scalar(text("SELECT id FROM attempt")) == "a"
        command.upgrade(alembic_config(conn), "head")
        assert conn.execute(select(t.attempt.c.id, t.attempt.c.subject_version)).one() == ("a", None)
        assert conn.scalar(select(func.count()).select_from(t.evaluation_run)) == 0


def test_contract_cases_are_run_and_stored_once(engine, db, root):
    from aegisflow.evaluation import import_command

    runs = import_command.run_contract_cases(root, s.REGISTRY, s.subject())
    assert len(runs) == len(load_cases(root).cases)
    assert {(r.verdict, r.reason, r.evidence_kind) for r in runs} == {("passed", "matched", "contract")}
    assert import_command.save(engine, import_command.Batch(contract_runs=runs)) == (len(runs), 0)
    again = import_command.run_contract_cases(root, s.REGISTRY, s.subject())
    assert import_command.save(engine, import_command.Batch(contract_runs=again)) == (0, len(runs))
