"""Kiểm tra quyền đọc kết quả đánh giá."""

from typing import cast

import pytest
from sqlalchemy import Connection, insert, select

from aegisflow.api.errors import ApiError
from aegisflow.ask_manager.access import Scope
from aegisflow.ask_manager.sources import unavailable
from aegisflow.ask_manager.system_tools import EvaluationsArgs, evaluations
from aegisflow.db import tables as t
from aegisflow.evaluation.cases import load_cases
from tests.evaluation import support as s

LEFT, RIGHT = s.subject("a"), s.subject("b")


@pytest.fixture
def root(tmp_path, app):
    root = s.corpus(tmp_path)
    s.use(app, root, LEFT)
    return root


def activate(engine, owner: str, *versions) -> None:
    with engine.begin() as conn:
        for revision, version in enumerate(versions, 1):
            conn.execute(
                insert(t.evaluation_version).values(
                    scope="global",
                    revision=revision,
                    subject_version=version.version,
                    subject=version.model_dump(mode="json"),
                    action="activate",
                    profile="test",
                    reason="test",
                    actor_id=owner,
                    command_key=f"evaluation-{revision}",
                )
            )


def owner_scope(owner: str, *project_ids: str) -> Scope:
    return Scope(actor_id=owner, is_owner=True, project_id=None, project_ids=project_ids)


def row_map(result):
    return [dict(zip(result.columns, row, strict=True)) for row in result.rows]


def test_evaluations_refuses_manager_without_query():
    scope = Scope(actor_id="manager", is_owner=False, project_id=None, project_ids=())
    with pytest.raises(ApiError) as error:
        evaluations(cast(Connection, None), scope, EvaluationsArgs())
    assert error.value.code == "forbidden"


def test_evaluations_matches_compare_api_for_two_versions(client, signed_in, engine, db, owner, root):
    case = s.case_of(root)
    activate(engine, owner, LEFT, RIGHT)
    s.import_runs(engine, root, s.scored(case, LEFT, tokens=100), s.scored(case, RIGHT, tokens=60))

    with engine.connect() as conn:
        result = evaluations(
            conn, owner_scope(owner), EvaluationsArgs(left=LEFT.version, right=RIGHT.version), s.NOW
        )
        assert unavailable(conn, owner, result.sources) == ()

    expected = client.get(
        "/api/v1/evaluations/compare",
        params={"left": LEFT.version, "right": RIGHT.version},
    ).json()["simulated"]
    assert row_map(result) == [
        {
            "kind": "simulated",
            "id": item["id"],
            "version": item["version"],
            "split": item["split"],
            "left": item["left"]["verdict"],
            "right": item["right"]["verdict"],
            "better": item["better"],
            "reasons": ", ".join(item["exclusionReasons"]) or None,
            "token_difference": item["tokenDifference"]["value"],
        }
        for item in expected
    ]


def test_evaluations_seals_holdout_comparison(engine, db, owner, root):
    case = s.case_of(root, "holdout")
    activate(engine, owner, LEFT, RIGHT)
    s.import_runs(engine, root, s.scored(case, LEFT, tokens=100), s.scored(case, RIGHT, tokens=60))

    with engine.connect() as conn:
        result = evaluations(
            conn, owner_scope(owner), EvaluationsArgs(left=LEFT.version, right=RIGHT.version)
        )

    [item] = row_map(result)
    assert (item["split"], item["better"], item["reasons"], item["token_difference"]) == (
        "holdout",
        None,
        None,
        None,
    )


def test_evaluations_defaults_to_active_and_newest_other(engine, owner, root):
    case = s.case_of(root)
    activate(engine, owner, LEFT, RIGHT)
    s.import_runs(engine, root, s.scored(case, LEFT, tokens=100), s.scored(case, RIGHT, tokens=60))

    with engine.connect() as conn:
        result = evaluations(conn, owner_scope(owner), EvaluationsArgs())

    assert result.rows[0][3:5] == ("train", "passed")


def test_evaluations_without_active_or_other_version_is_missing(engine, owner, root):
    case = s.case_of(root)
    s.import_runs(engine, root, s.scored(case, LEFT))
    scope = owner_scope(owner)
    with engine.connect() as conn:
        with pytest.raises(ApiError) as no_active:
            evaluations(conn, scope, EvaluationsArgs())
    assert no_active.value.status == 404

    activate(engine, owner, LEFT)
    with engine.connect() as conn:
        with pytest.raises(ApiError) as no_other:
            evaluations(conn, scope, EvaluationsArgs())
    assert no_other.value.status == 404


def test_evaluations_hides_project_case_outside_scope(engine, owner, make_project, seed_gate, root):
    allowed = make_project("allowed")
    foreign = make_project("foreign")
    gate = seed_gate(foreign)
    case = s.case_of(root)
    foreign_case = next(
        c for c in load_cases(root).cases if c.case.workflow is None and c.case.id != case.case.id
    )
    activate(engine, owner, LEFT, RIGHT)
    with engine.connect() as conn:
        attempt_id = conn.scalar(
            select(t.artifact.c.attempt_id).where(
                t.artifact.c.project_id == foreign,
                t.artifact.c.request_id == gate.request_id,
            )
        )
    runs = [s.scored(case, LEFT), s.scored(case, RIGHT)]
    for version in (LEFT, RIGHT):
        run = s.scored(
            foreign_case,
            version,
            origin={"project_id": foreign, "request_id": gate.request_id, "attempt_id": attempt_id},
        )
        run["run"]["attempt"] = attempt_id
        for evidence in run["evidence"]:
            evidence["attempt"] = attempt_id
        runs.append(run)
    s.import_runs(engine, root, *runs)

    with engine.connect() as conn:
        result = evaluations(
            conn,
            owner_scope(owner, allowed),
            EvaluationsArgs(left=LEFT.version, right=RIGHT.version),
        )

    assert {row[1] for row in result.rows} == {case.case.id}
    assert all(row[4:6] == ("passed", "passed") for row in result.rows)


def test_evaluations_cuts_25_cases_and_reports_count(engine, owner, root):
    cases = tuple(c for c in load_cases(root).cases if c.case.workflow is None)[:25]
    assert len(cases) == 25
    activate(engine, owner, LEFT, RIGHT)
    s.import_runs(
        engine,
        root,
        *(run for case in cases for run in (s.scored(case, LEFT), s.scored(case, RIGHT, tokens=60))),
    )

    with engine.connect() as conn:
        result = evaluations(
            conn, owner_scope(owner), EvaluationsArgs(left=LEFT.version, right=RIGHT.version)
        )

    assert len(result.rows) == 20
    assert result.more is True
    assert result.text == "Compared cases: 25"


def test_evaluations_runs_inside_read_only_transaction(engine, owner, root):
    case = s.case_of(root)
    activate(engine, owner, LEFT, RIGHT)
    s.import_runs(engine, root, s.scored(case, LEFT), s.scored(case, RIGHT))
    with engine.connect() as conn:
        transaction = conn.begin()
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        try:
            result = evaluations(
                conn, owner_scope(owner), EvaluationsArgs(left=LEFT.version, right=RIGHT.version)
            )
            assert result.sources
            assert unavailable(conn, owner, result.sources) == ()
        finally:
            transaction.rollback()
