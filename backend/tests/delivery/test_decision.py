import json
import re

import pytest

from aegisflow.delivery.decision import (
    ExportRejected,
    compare_small,
    read_export,
    summarize,
    with_owner_decision,
)


def line(kind, **values):
    return json.dumps({"kind": kind, **values}, separators=(",", ":"))


def export(*records, digest="checks-v1", cached=False):
    return (
        line("source", name="ai-office", cached_in_input=cached, checks_digest=digest)
        + "\n"
        + "\n".join(records)
        + "\n"
    ).encode()


def request(request_id, *, workflow="small", outcome="succeeded", first_pass=True, repairs=0, eq="p"):
    return line(
        "request",
        id=request_id,
        workflow=workflow,
        outcome=outcome,
        first_pass=first_pass,
        repair_rounds=repairs,
        equivalence=eq,
    )


def run(
    run_id,
    request_id=None,
    *,
    task_request_id=None,
    stage="build",
    status="done",
    inp: int | None = 100,
    out: int | None = 50,
    cache: int | None = 0,
):
    return line(
        "run",
        id=run_id,
        request_id=request_id,
        task_request_id=task_request_id,
        stage=stage,
        status=status,
        input_tokens=inp,
        output_tokens=out,
        cached_tokens=cache,
    )


def test_read_export_deduplicates_identical_runs_and_rejects_bad_duplicates():
    record = run("run-1", "req-1")
    parsed = read_export(export(request("req-1"), record, record))
    assert len(parsed.runs) == 1

    with pytest.raises(ExportRejected) as error:
        read_export(export(request("req-1"), record, run("run-1", "req-1", inp=101)))
    assert error.value.code == "duplicate_run"
    assert error.value.line == 4


def test_read_export_quarantines_conflicting_links_and_reports_shared_runs():
    parsed = read_export(
        export(
            request("req-1"),
            request("req-2", eq="other"),
            run("conflict", "req-1", task_request_id="req-2"),
            run("shared"),
        )
    )
    assert len(parsed.conflicting) == 1
    assert parsed.shared == ("shared",)
    assert all(item.id != "conflict" for item in parsed.runs)


def test_read_export_is_strict_and_has_a_size_limit():
    with pytest.raises(ExportRejected) as error:
        read_export(export(request("req-1"))[:-1] + b",\n")
    assert error.value.code == "bad_line"
    with pytest.raises(ExportRejected) as error:
        read_export(b"{}\n" * (50 * 1024 * 1024 // 3 + 1))
    assert error.value.code == "too_large"


def test_summarize_counts_all_runs_and_divides_two_successes():
    parsed = read_export(
        export(
            request("a", repairs=1),
            request("b", repairs=3, eq="b"),
            run("a1", "a", inp=100, out=0),
            run("a2", "a", inp=100, out=0),
            run("b1", "b", inp=100, out=0),
            run("failed", "b", status="failed", inp=0, out=0),
        )
    )
    summary = summarize(parsed, workflow="small")
    assert (summary.requests, summary.succeeded, summary.success_rate) == (2, 2, 1.0)
    assert summary.total_tokens == 300
    assert summary.tokens_per_success == 150
    assert summary.median_repair_rounds == 2


def test_summarize_unknown_usage_zero_success_and_nearest_rank_percentiles():
    records = [request(f"r{i}", first_pass=False, repairs=i, eq=str(i)) for i in range(1, 6)]
    records += [run(f"run{i}", f"r{i}", inp=i * 10, out=i * 5) for i in range(1, 6)]
    records += [run("unknown", "r1", inp=None, out=10, cache=None)]
    summary = summarize(read_export(export(*records)), workflow="small")
    assert summary.median_tokens_per_request is None
    assert summary.p90_tokens_per_request is None
    assert summary.missing_usage_share == 1 / 6
    assert summary.missing_cache_share == 1 / 6

    no_success = summarize(
        read_export(export(request("r", outcome="failed"), run("x", "r", inp=10, out=10))),
        workflow="small",
    )
    assert no_success.tokens_per_success is None


def test_cached_tokens_are_not_added_twice_for_either_convention():
    parsed = read_export(export(request("r"), run("x", "r", inp=100, out=20, cache=40), cached=True))
    assert summarize(parsed, workflow="small").total_tokens == 120
    parsed = read_export(export(request("r"), run("x", "r", inp=60, out=20, cache=40), cached=False))
    assert summarize(parsed, workflow="small").total_tokens == 120


def pair_export(prefix, *, digest="checks-v1", success=True, inp=100, out=50):
    return read_export(
        export(
            request(f"{prefix}-req", outcome="succeeded" if success else "failed", eq="same"),
            run(f"{prefix}-run", f"{prefix}-req", inp=inp, out=out),
            digest=digest,
        )
    )


def test_compare_small_requires_four_pairs_and_owner_decision_is_separate():
    adlc = pair_export("a")
    office = pair_export("o")
    report = compare_small(adlc, office, min_pairs=5)
    assert report.verdict == "inconclusive"
    assert "fewer_pairs" in report.reasons
    assert report.owner_decision is None
    decided = with_owner_decision(report, "continue", "owner", None)
    assert decided.owner_decision is not None
    assert decided.owner_decision.decision == "continue"


def test_compare_small_stops_for_lower_success_rate_even_when_cheaper():
    adlc = read_export(export(request("a", outcome="failed", eq="same"), run("ar", "a", inp=10, out=10)))
    office = read_export(
        export(request("o", outcome="succeeded", eq="same"), run("or", "o", inp=100, out=100))
    )
    report = compare_small(adlc, office, min_pairs=1)
    assert report.verdict == "inconclusive"
    assert "lower_success_rate" in report.reasons


def test_compare_small_reports_checks_and_missing_data():
    report = compare_small(pair_export("a", digest="one"), pair_export("o", digest="two"), min_pairs=1)
    assert report.verdict == "inconclusive"
    assert "different_checks" in report.reasons


def test_sql_is_read_only_and_uses_only_the_declared_columns():
    sql = open("scripts/export-ai-office.sql", encoding="utf-8").read()
    assert re.search(r"BEGIN\s+READ\s+ONLY", sql, re.I)
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE)\b", sql, re.I)
    allowed = {
        "ai_office_requests",
        "id",
        "workflow_id",
        "state",
        "ai_office_agent_runs",
        "task_run_id",
        "request_id",
        "stage",
        "status",
        "input_tokens",
        "output_tokens",
        "cached_tokens",
        "ai_office_task_runs",
        "task_id",
        "attempt",
        "ai_office_tasks",
        "plan_id",
        "ai_office_plans",
    }
    words = set(re.findall(r"\b[a-z_][a-z_0-9]*\b", sql.lower()))
    sql_words = {
        word
        for word in words
        if "_" in word
        and word
        not in {
            "json_build_object",
            "read_only",
            "cached_in_input",
            "checks_digest",
            "first_pass",
            "repair_rounds",
            "task_request_id",
        }
    }
    assert sql_words <= allowed


def test_compare_uses_only_finished_pairs():
    base = compare_small(pair_export("a"), pair_export("o"), min_pairs=1)
    left = read_export(
        export(
            request("a-req", eq="same"),
            run("a-run", "a-req"),
            request("extra", workflow="other", eq="extra"),
            run("extra-run", "extra", inp=None),
            request("open", outcome="open", eq="open"),
        )
    )
    right = read_export(
        export(
            request("o-req", eq="same"),
            run("o-run", "o-req"),
            request("open-o", eq="open"),
            run("open-run", "open-o"),
        )
    )
    assert compare_small(left, right, min_pairs=1) == base


def test_unknown_usage_and_requests_without_runs():
    data = read_export(
        export(
            request("a", eq="a"),
            request("b", eq="b"),
            run("known", "a", inp=10, out=5),
            run("unknown", "a", cache=None),
        )
    )
    summary = summarize(data, workflow="small")
    assert summary.known_tokens == 15
    assert summary.total_tokens is None
    assert summary.tokens_per_success is None
    assert summary.median_tokens_per_request is None
    assert summary.p90_tokens_per_request is None
    assert summary.requests_without_runs == 1
    assert "missing_usage" in compare_small(data, data, min_pairs=1).reasons
    no_runs = read_export(export(request("a")))
    assert "missing_usage" in compare_small(no_runs, no_runs, min_pairs=1).reasons


def test_no_success_on_either_side_keeps_computable_reasons():
    report = compare_small(pair_export("a", success=False), pair_export("o"), min_pairs=1)
    assert report.verdict == "inconclusive"
    assert "no_success" in report.reasons
    assert "lower_success_rate" in report.reasons


def test_request_and_quarantined_run_duplicates_and_unknown_links():
    r = request("a", eq="a")
    assert len(read_export(export(r, r)).requests) == 1
    with pytest.raises(ExportRejected, match="duplicate_request"):
        read_export(export(r, request("a", eq="a", outcome="failed")))
    with pytest.raises(ExportRejected, match="duplicate_equivalence"):
        read_export(export(r, request("b", eq="a")))
    conflict = run("x", "a", task_request_id="b")
    parsed = read_export(export(r, request("b", eq="b"), conflict, conflict))
    assert len(parsed.conflicting) == 1
    with pytest.raises(ExportRejected, match="duplicate_run"):
        read_export(export(r, request("b", eq="b"), conflict, run("x", "a", task_request_id="b", inp=3)))
    with pytest.raises(ExportRejected) as error:
        read_export(export(run("x", "missing"), r))
    assert (error.value.code, error.value.line) == ("unknown_request", 2)
    assert len(read_export(export(run("x", "a"), r)).runs) == 1


def test_percentiles_use_median_and_nearest_rank():
    assert summarize.__doc__ is not None
    assert "statistics.median" in summarize.__doc__
    records = [request(str(i), eq=str(i)) for i in range(10)]
    records += [run("run" + str(i), str(i), inp=i, out=0) for i in range(10)]
    summary = summarize(read_export(export(*records)), workflow="small")
    assert summary.median_tokens_per_request == 4.5
    assert summary.p90_tokens_per_request == 8


def test_sql_export_preserves_order_and_unknown_values():
    sql = open("scripts/export-ai-office.sql", encoding="utf-8").read()
    assert not re.search(r"\bCOPY\b", sql, re.I)
    assert re.search(r"ORDER\s+BY", sql, re.I)
    assert re.search(r"COALESCE\s*\(\s*r\.workflow_id\s*,\s*'unknown'", sql, re.I)
    assert ":'checks_digest'" in sql
    assert re.search(r"psql\s+-q\s+-v", sql)
    assert re.search(r"psql\s+-q\s+-v\s+checks_digest=.*-At\s+-f", sql)
    assert re.search(r"CASE\s+WHEN\s+EXISTS", sql, re.I)
    assert re.search(r"'equivalence'\s*,\s*NULL", sql, re.I)


def test_read_export_preserves_shared_run_records_and_deduplicates_links():
    parsed = read_export(
        export(
            request("req-1"),
            request("req-2", eq="other"),
            run("linked", "req-1", task_request_id="req-1"),
            run("conflict", "req-1", task_request_id="req-2"),
            run("shared", inp=20, out=5),
        )
    )
    assert [item.id for item in parsed.runs] == ["linked"]
    assert [item.id for item in parsed.conflicting] == ["conflict"]
    assert [item.id for item in parsed.shared_runs] == ["shared"]
    assert parsed.shared_runs[0].input_tokens == 20
