from typing import Any

import pytest

from aegisflow.evaluation.regression import Fact, Scenario, evaluate


def test_decision_and_digest_are_stable():
    scenario = Scenario(id="normal", version="1", seed=42, fault="none")
    facts = (Fact(name="accepted", expected=1, observed=1),)
    first = evaluate(scenario, facts, capabilities=())
    assert first.decision == "passed"
    assert first.digest == evaluate(scenario, facts, capabilities=()).digest
    assert (
        evaluate(scenario, (Fact(name="accepted", expected=1, observed=2),), capabilities=()).decision
        == "failed"
    )


def test_missing_capabilities_are_blocked():
    for capability in ("compaction", "external-index"):
        scenario = Scenario(id=capability, version="1", seed=42, fault="none", capability=capability)
        result = evaluate(scenario, (), capabilities=())
        assert result.decision == "blocked"
        assert result.code == "missing_capability"


def test_files_oracle_rejects_extra_file(tmp_path):
    from aegisflow.evaluation.regression import file_facts

    (tmp_path / "sha256").mkdir()
    (tmp_path / "run").mkdir()
    (tmp_path / "sha256" / "blob").write_bytes(b"blob")
    (tmp_path / "run" / "output").write_bytes(b"output")
    assert file_facts(None, tmp_path)[0].observed == 0
    (tmp_path / "outside").write_bytes(b"extra")
    assert file_facts(None, tmp_path)[0].observed == 1


@pytest.fixture
def oracle_rows(client, signed_in, engine, scenario):
    from aegisflow.evaluation.regression import (
        read_accepted,
        read_effects,
        read_ledger,
    )
    from tests.orchestration.test_simulation_faults import finish

    finish(client, signed_in, engine, scenario)
    # Lập dữ kiện tác động: adapter giả không ghi external_operation.
    from sqlalchemy import insert

    from aegisflow.db import tables as t

    with engine.begin() as conn:
        conn.execute(
            insert(t.external_operation).values(
                project_id=scenario[0],
                request_id=scenario[1],
                id="effect-fixture",
                kind="pull_request",
                head_sha="fixture",
                status="confirmed",
            )
        )
    with engine.connect() as conn:
        return tuple(
            reader(conn, scenario[0], scenario[1]) for reader in (read_accepted, read_ledger, read_effects)
        )


def test_database_oracles_clean(oracle_rows):
    from aegisflow.evaluation.regression import accepted_facts, effect_facts, ledger_facts

    for rows, judge in zip(oracle_rows, (accepted_facts, ledger_facts, effect_facts), strict=True):
        assert rows
        assert all(f.observed == f.expected == 0 for f in judge(rows))


@pytest.mark.parametrize(("kind", "rejected"), [("unfinished_diff", 0), ("diff", 1)])
def test_unfinished_diff_is_not_an_output_of_a_rejected_attempt(
    client, signed_in, engine, scenario, kind, rejected
):
    from sqlalchemy import insert

    from aegisflow.db import tables as t
    from aegisflow.evaluation.regression import accepted_facts, read_accepted
    from tests.api.conftest import artifact_row
    from tests.orchestration.conftest import REGISTRY

    project, request = scenario[0], scenario[1]
    where = dict(project_id=project, request_id=request)
    stage = REGISTRY.workflows["feature"].planning[0]
    with engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                **where, id="cut-run", stage_id=stage, scope="request", status="failed", revision=1
            )
        )
        conn.execute(
            insert(t.attempt).values(
                **where, id="cut", stage_run_id="cut-run", generation=1, policy_epoch=0, error_kind="quota"
            )
        )
        row = artifact_row(project, request, "cut-run", "cut", kind, content=None)
        conn.execute(insert(t.artifact).values(**row))
        facts = {fact.name: fact.observed for fact in accepted_facts(read_accepted(conn, project, request))}
    assert facts["artifacts_of_rejected"] == rejected


@pytest.mark.parametrize(
    "name",
    [
        "accepted_missing",
        "accepted_twice",
        "accepted_old_generation",
        "artifacts_of_rejected",
        "reservations_open",
        "spent_mismatch",
        "usage_unknown",
        "fund_mismatch",
        "effects_repeated",
        "effects_unsettled",
    ],
)
def test_database_oracle_detects_damage(name, oracle_rows):
    from aegisflow.evaluation.regression import accepted_facts, effect_facts, ledger_facts

    accepted, ledger, effects = oracle_rows
    if name.startswith(("accepted_", "artifacts_")):
        artifact = next(r for r in accepted if r["type"] == "artifact")
        attempt = next(r for r in accepted if r["type"] == "attempt" and r["id"] == artifact["attempt_id"])
        run = next(r for r in accepted if r["type"] == "run" and r["id"] == attempt["run_id"])
        rows: list[dict[str, Any]] = [run.copy(), attempt.copy(), artifact.copy()]
    elif name in {"reservations_open", "spent_mismatch", "usage_unknown", "fund_mismatch"}:
        usage = next(r for r in ledger if r["type"] == "usage")
        reservation = next(
            r for r in ledger if r["type"] == "reservation" and r["id"] == usage["reservation_id"]
        )
        fund = next(r for r in ledger if r["type"] == "fund" and r["reservation_id"] == reservation["id"])
        rows = [reservation.copy(), usage.copy(), fund.copy()]
    else:
        rows = [effects[0].copy()]
    if name == "accepted_missing":
        rows[1]["error"] = "failure"
        rows.pop(2)
    elif name == "accepted_twice":
        rows.append(rows[1] | {"id": "b"})
    elif name == "accepted_old_generation":
        rows.append(rows[1] | {"id": "b", "generation": rows[1]["generation"] + 1, "error": "failure"})
    elif name == "artifacts_of_rejected":
        rows.append(rows[1] | {"id": "b", "error": "failure"})
        rows[2]["attempt_id"] = "b"
    elif name == "reservations_open":
        rows[0]["status"] = "pending"
    elif name == "spent_mismatch":
        rows[1]["output"] += 1
    elif name == "usage_unknown":
        rows[1]["output"] = None
    elif name == "fund_mismatch":
        rows[2]["spent"] += 1
    elif name == "effects_repeated":
        rows.append(rows[0].copy())
    else:
        rows[0]["status"] = "unknown"
    judge = (
        accepted_facts
        if name.startswith(("accepted_", "artifacts_"))
        else ledger_facts
        if name in {"reservations_open", "spent_mismatch", "usage_unknown", "fund_mismatch"}
        else effect_facts
    )
    assert [f.name for f in judge(tuple(rows)) if f.observed != f.expected] == [name]
