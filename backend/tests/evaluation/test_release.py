import json
import random
import subprocess
import sys
from datetime import UTC, datetime

import pytest
import yaml

from aegisflow.evaluation.release import (
    CODES,
    Approval,
    Current,
    Facts,
    code_status,
    evaluate_release,
    load_matrix,
    receipt_from_junit,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def matrix_file(tmp_path, *, open_claim=False):
    rows = [
        {
            "code": code,
            "situation": "Tình huống kiểm thử.",
            "profiles": ["linux", "wsl", "windows"],
            "required_evidence": "simulated",
            "claims": [
                {
                    "claim": "Kiểm tra",
                    "tests": [] if open_claim and i == 0 else [{"suite": "pytest", "id": "test_a::test_x"}],
                    **({"open_reason": "Chưa có test"} if open_claim and i == 0 else {}),
                }
            ],
        }
        for i, code in enumerate(CODES)
    ]
    path = tmp_path / "matrix.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "entries": rows,
                "dependencies": {p: ["core", "K12"] for p in ("linux", "wsl", "windows")},
                "capabilities": {p: ["release"] for p in ("linux", "wsl", "windows")},
            }
        ),
        encoding="utf-8",
    )
    return path


def facts(**changes):
    values = dict(
        suite="pytest",
        profile="linux",
        commit="abc",
        cli="codex",
        cli_version="1",
        image_digest="sha256:abc",
        os="linux",
        evidence="simulated",
        when=NOW,
    )
    values.update(changes)
    return Facts.model_validate(values)


def current(**changes):
    values = dict(profile="linux", commit="abc", image_digest="sha256:abc", clis={"codex": "1"})
    values.update(changes)
    return Current.model_validate(values)


def receipt(f=None, case=b'<testcase classname="test_a" name="test_x"/>'):
    return receipt_from_junit(b"<testsuite>" + case + b"</testsuite>", f or facts())


def decision(matrix, receipts, current=None, capabilities=None):
    return evaluate_release(
        "linux",
        matrix,
        receipts,
        current or globals()["current"](),
        dependencies={"core": True, "K12": True},
        capabilities=capabilities
        if capabilities is not None
        else {"release": {"approved": True, "by": "owner", "when": NOW}},
    )


def test_green_and_complete(tmp_path):
    matrix = load_matrix(matrix_file(tmp_path))
    assert len(CODES) == 13
    assert decision(matrix, (receipt(),)).allowed
    assert not decision(matrix, (receipt(),), capabilities={"release": {"approved": False}}).allowed
    assert code_status(matrix, CODES[0], "wsl", (receipt(),), current(profile="wsl")).state == "not_measured"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"commit": "old"}, "other_commit"),
        ({"cli_version": "old"}, "other_cli"),
        ({"cli": "other"}, "other_cli"),
        ({"image_digest": "old"}, "other_image"),
        ({"profile": "wsl"}, "other_profile"),
        ({"evidence": "contract"}, "weaker_evidence"),
    ],
)
def test_wrong_facts(tmp_path, change, reason):
    status = code_status(
        load_matrix(matrix_file(tmp_path)), CODES[0], "linux", (receipt(facts(**change)),), current()
    )
    assert status.tests[0].reason == reason
    assert status.state != "met"


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        (b"", "missing"),
        (b'<testcase classname="test_a" name="test_x"><failure/></testcase>', "failed"),
        (b'<testcase classname="test_a" name="test_x"><skipped/></testcase>', "skipped"),
        (
            b'<testcase classname="test_a" name="test_x[a]"/>'
            b'<testcase classname="test_a" name="test_x[b]"><skipped/></testcase>',
            "skipped",
        ),
    ],
)
def test_junit_results(tmp_path, case, reason):
    status = code_status(
        load_matrix(matrix_file(tmp_path)), CODES[0], "linux", (receipt(case=case),), current()
    )
    assert status.tests[0].reason == reason
    assert status.state != "met"


def test_newer_and_conflict(tmp_path):
    matrix = load_matrix(matrix_file(tmp_path))
    bad = receipt(case=b'<testcase classname="test_a" name="test_x"><failure/></testcase>')
    assert (
        code_status(matrix, CODES[0], "linux", (receipt(), bad), current()).tests[0].reason == "conflicting"
    )
    later = bad.model_copy(update={"when": NOW.replace(year=2027)})
    assert code_status(matrix, CODES[0], "linux", (receipt(), later), current()).tests[0].reason == "failed"


def test_open_and_invalid_matrix(tmp_path):
    assert not decision(load_matrix(matrix_file(tmp_path, open_claim=True)), (receipt(),)).allowed
    path = matrix_file(tmp_path)
    data = yaml.safe_load(path.read_text())
    rows = data["entries"]
    for changed in (
        rows[:-1],
        rows + [rows[0]],
        [{**rows[0], "code": "P9-9"}] + rows[1:],
        [{**rows[0], "claims": []}] + rows[1:],
    ):
        path.write_text(yaml.safe_dump({**data, "entries": changed}))
        with pytest.raises(ValueError):
            load_matrix(path)


def test_monotone_fixed_seed(tmp_path):
    matrix = load_matrix(matrix_file(tmp_path))
    rng = random.Random(41)
    for _ in range(50):
        original = receipt(
            case=rng.choice(
                [
                    b'<testcase classname="test_a" name="test_x"/>',
                    b'<testcase classname="test_a" name="test_x"><failure/></testcase>',
                ]
            )
        )
        before = decision(matrix, (original,)).allowed
        assert not decision(matrix, ()).allowed or before
        worse = receipt(case=b'<testcase classname="test_a" name="test_x"><failure/></testcase>')
        assert not decision(matrix, (worse,)).allowed or before


def test_command(tmp_path):
    path = matrix_file(tmp_path)
    junit = tmp_path / "junit.xml"
    junit.write_bytes(b'<testsuite><testcase classname="test_a" name="test_x"/></testsuite>')
    f = tmp_path / "facts.json"
    f.write_text(
        json.dumps(
            {
                "current": current().model_dump(mode="json"),
                "receipts": [{"junit": "junit.xml", **facts().model_dump(mode="json")}],
                "dependencies": {"core": True, "K12": True},
                "capabilities": {"release": {"approved": True, "by": "owner", "when": NOW.isoformat()}},
            }
        )
    )
    command = [
        sys.executable,
        "-m",
        "aegisflow.evaluation.release",
        "--matrix",
        str(path),
        "--facts",
        str(f),
        "--json",
    ]
    assert subprocess.run(command, capture_output=True, check=False).returncode == 0
    junit.write_bytes(b"<testsuite/>")
    assert subprocess.run(command, capture_output=True, check=False).returncode == 1
    junit.write_bytes(b"invalid")
    assert subprocess.run(command, capture_output=True, check=False).returncode == 2


def test_real_pytest_node_id(tmp_path):
    path = matrix_file(tmp_path)
    data = yaml.safe_load(path.read_text())
    rows = data["entries"]
    for row in rows:
        row["claims"][0]["tests"][0]["id"] = "tests/test_a.py::TestGroup::test_x"
    path.write_text(yaml.safe_dump(data))
    report = receipt(case=b'<testcase classname="tests.test_a.TestGroup" name="test_x"/>')
    assert decision(load_matrix(path), (report,)).allowed


def test_multiple_clis_and_matching_commit(tmp_path):
    matrix = load_matrix(matrix_file(tmp_path))
    both = current(clis={"codex": "2", "other": "1"})
    old = receipt(facts(cli_version="1"))
    good = receipt(facts(cli="other"))
    assert code_status(matrix, CODES[0], "linux", (old,), both).tests[0].reason == "other_cli"
    assert code_status(matrix, CODES[0], "linux", (old, good), both).state == "met"
    bad = receipt(facts(cli_version="2"), b'<testcase classname="test_a" name="test_x"><failure/></testcase>')
    assert code_status(matrix, CODES[0], "linux", (bad, good), both).tests[0].reason == "failed"
    later = receipt(facts(commit="old", when=NOW.replace(year=2027)))
    assert code_status(matrix, CODES[0], "linux", (receipt(), later), current()).state == "met"


def test_evidence_recency_and_open_text(tmp_path):
    path = matrix_file(tmp_path)
    data = yaml.safe_load(path.read_text())
    data["entries"][0]["required_evidence"] = "live"
    path.write_text(yaml.safe_dump(data))
    matrix = load_matrix(path)
    live = receipt(facts(evidence="live"))
    weak = receipt(facts(when=NOW.replace(year=2027)))
    assert code_status(matrix, CODES[0], "linux", (live, weak), current()).state == "met"
    bad = receipt(
        facts(when=NOW.replace(year=2027)),
        b'<testcase classname="test_a" name="test_x"><failure/></testcase>',
    )
    assert code_status(matrix, CODES[0], "linux", (live, bad), current()).tests[0].reason == "failed"
    data["entries"][0]["claims"][0]["open_reason"] = "Chưa duyệt"
    path.write_text(yaml.safe_dump(data))
    assert (
        "Chưa duyệt"
        in code_status(load_matrix(path), CODES[0], "linux", (live,), current()).model_dump_json()
    )


def test_required_names_missing_and_unknown(tmp_path):
    matrix = load_matrix(matrix_file(tmp_path))
    result = evaluate_release("linux", matrix, (receipt(),), current(), dependencies={}, capabilities={})
    assert not result.allowed
    assert {x.name for x in result.dependencies} == {"core", "K12"}
    assert all(x.reason == "missing" for x in result.dependencies + result.capabilities)
    with pytest.raises(ValueError, match="unknown_name"):
        evaluate_release(
            "linux", matrix, (receipt(),), current(), dependencies={"unknown": True}, capabilities={}
        )


def test_command_old_commit_and_paths(tmp_path):
    path = matrix_file(tmp_path)
    (tmp_path / "junit.xml").write_bytes(
        b'<testsuite><testcase classname="test_a" name="test_x"/></testsuite>'
    )
    f = tmp_path / "facts.json"
    data = {
        "current": current().model_dump(mode="json"),
        "receipts": [{"junit": "junit.xml", **facts(commit="old").model_dump(mode="json")}],
        "dependencies": {"core": True, "K12": True},
        "capabilities": {"release": {"approved": True, "by": "owner", "when": NOW.isoformat()}},
    }
    command = [sys.executable, "-m", "aegisflow.evaluation.release", "--matrix", str(path), "--facts", str(f)]
    f.write_text(json.dumps(data))
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 1 and "other_commit" in result.stdout
    with (tmp_path / "large.xml").open("wb") as stream:
        stream.truncate(16 * 1024 * 1024 + 1)
    data["receipts"][0]["junit"] = "large.xml"
    f.write_text(json.dumps(data))
    assert subprocess.run(command, capture_output=True, check=False).returncode == 2
    for name in ("../junit.xml", str(tmp_path / "junit.xml"), "link.xml"):
        (tmp_path / "link.xml").symlink_to(tmp_path / "junit.xml") if not (
            tmp_path / "link.xml"
        ).is_symlink() else None
        data["receipts"][0]["junit"] = name
        f.write_text(json.dumps(data))
        assert subprocess.run(command, capture_output=True, check=False).returncode == 2


def test_random_release_invariants(tmp_path):
    matrix = load_matrix(matrix_file(tmp_path))
    rng = random.Random(1605)
    failed = b'<testcase classname="test_a" name="test_x"><failure/></testcase>'
    passed = b'<testcase classname="test_a" name="test_x"/>'
    for _ in range(350):
        clis = {"codex": "1"} | ({"other": "1"} if rng.choice((True, False)) else {})
        cur = current(clis=clis)
        rs = tuple(
            receipt(
                facts(
                    cli=rng.choice(tuple(clis)),
                    cli_version=rng.choice(("1", "2")),
                    commit=rng.choice(("abc", "old")),
                    image_digest=rng.choice(("sha256:abc", "old")),
                    profile=rng.choice(("linux", "wsl")),
                    evidence=rng.choice(("contract", "simulated", "live")),
                    when=NOW.replace(year=rng.choice((2026, 2027, 2028))),
                ),
                rng.choice((passed, failed)),
            )
            for _ in range(rng.randrange(4))
        )
        deps = {name: rng.choice((True, False)) for name in ("core", "K12")}
        cap: dict[str, Approval | dict] = {
            "release": {"approved": rng.choice((True, False)), "by": "owner", "when": NOW}
        }
        result = evaluate_release("linux", matrix, rs, cur, dependencies=deps, capabilities=cap)
        fitting = [
            r
            for r in rs
            if r.profile == "linux"
            and r.commit == "abc"
            and r.image_digest == "sha256:abc"
            and clis.get(r.cli) == r.cli_version
        ]

        def naive(deps=deps, cap=cap, fitting=fitting, clis=clis):
            if (
                not all(deps.values())
                or not (
                    cap["release"].approved
                    if isinstance(cap["release"], Approval)
                    else cap["release"]["approved"]
                )
                or not fitting
            ):
                return False
            for cli in clis:
                group = [r for r in fitting if r.cli == cli]
                if not group:
                    continue
                latest = max(r.when for r in group)
                if any(r.tests[0].status != "passed" for r in group if r.when == latest):
                    return False
                strong = [r for r in group if r.evidence != "contract"]
                if not strong:
                    return False
                latest = max(r.when for r in strong)
                if any(r.tests[0].status != "passed" for r in strong if r.when == latest):
                    return False
            return True

        assert result.allowed == naive()
        if not result.allowed:
            removed_dep = dict(deps)
            removed_dep.pop("K12")
            assert not evaluate_release(
                "linux", matrix, rs, cur, dependencies=removed_dep, capabilities=cap
            ).allowed
            assert not evaluate_release("linux", matrix, rs, cur, dependencies=deps, capabilities={}).allowed
            if len(fitting) == 1:
                assert not evaluate_release(
                    "linux",
                    matrix,
                    tuple(r for r in rs if r is not fitting[0]),
                    cur,
                    dependencies=deps,
                    capabilities=cap,
                ).allowed
            for i, r in enumerate(rs):
                if r.tests[0].status == "passed":
                    worse = r.model_copy(
                        update={"tests": (r.tests[0].model_copy(update={"status": "failed"}),)}
                    )
                    assert not evaluate_release(
                        "linux",
                        matrix,
                        rs[:i] + (worse,) + rs[i + 1 :],
                        cur,
                        dependencies=deps,
                        capabilities=cap,
                    ).allowed


def test_distinct_claims_follow_their_cli(tmp_path):
    path = matrix_file(tmp_path)
    data = yaml.safe_load(path.read_text())
    data["entries"][0]["claims"].append(
        {"claim": "Other", "tests": [{"suite": "pytest", "id": "test_b::test_y"}]}
    )
    path.write_text(yaml.safe_dump(data))
    a = receipt(facts(cli="codex"))
    b = receipt(facts(cli="other"), b'<testcase classname="test_b" name="test_y"/>')
    status = code_status(
        load_matrix(path), CODES[0], "linux", (a, b), current(clis={"codex": "2", "other": "1"})
    )
    assert [x.reason for x in status.tests] == ["other_cli", None]


def test_weak_and_strong_failure_order(tmp_path):
    path = matrix_file(tmp_path)
    data = yaml.safe_load(path.read_text())
    data["entries"][0]["required_evidence"] = "live"
    path.write_text(yaml.safe_dump(data))
    bad = receipt(facts(evidence="live"), b'<testcase classname="test_a" name="test_x"><failure/></testcase>')
    weak = receipt(facts(when=NOW.replace(year=2027)))
    assert (
        code_status(load_matrix(path), CODES[0], "linux", (bad, weak), current()).tests[0].reason
        == "weaker_evidence"
    )
    same = receipt(facts(evidence="live", os="other"))
    assert (
        code_status(
            load_matrix(path), CODES[0], "linux", (receipt(facts(evidence="live")), same), current()
        ).state
        == "met"
    )


def test_k12_missing(tmp_path):
    matrix = load_matrix(matrix_file(tmp_path))
    result = evaluate_release(
        "linux",
        matrix,
        (receipt(),),
        current(),
        dependencies={"core": True},
        capabilities={"release": {"approved": True, "by": "owner", "when": NOW}},
    )
    assert not result.allowed and "dependency:K12" in result.missing
