import json
import os
import subprocess
import sys

import pytest
from sqlalchemy import select

from aegisflow.db import tables as t
from tests.evaluation import support as s


@pytest.fixture
def root(tmp_path):
    return s.corpus(tmp_path)


def run(module, root, database_url, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("YUCREW_")} | {
        "PYTHONPATH": str(s.ROOT / "backend"),
        "YUCREW_DATABASE_URL": database_url,
        "YUCREW_DATA_DIR": str(root),
    }
    return subprocess.run(
        [sys.executable, "-m", f"aegisflow.evaluation.{module}", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_operator_imports_runs_receipts_and_office(engine, db, root, database_url):
    printed = json.loads(run("subject", root, database_url).stdout)
    case = s.case_of(root)
    item = s.scored(case, s.subject()) | {"subject": printed["subject"]}
    (root / "results.json").write_text(json.dumps({"runs": [item]}))
    s.import_release(engine, root)  # tạo facts.json và junit.xml
    export, pairs = office_files(root)
    args = ("--root", str(root), "--results", "results.json", "--facts", "facts.json")
    args += ("--office", str(export), "--cohort", str(pairs))
    result = run("import_command", root, database_url, *args)
    assert (result.returncode, result.stdout) == (0, "added=2 unchanged=2\n"), result.stderr
    assert run("import_command", root, database_url, *args).stdout == "added=0 unchanged=4\n"
    assert db.scalar(select(t.evaluation_run.c.subject_version)) == printed["version"]
    office = db.scalar(select(t.evaluation_receipt.c.payload).where(t.evaluation_receipt.c.kind == "office"))
    assert office["overall"]["left"]["total_tokens"] == 50
    assert office["overall"]["right"]["total_tokens"] is None


def office_files(root):
    shared = dict(base="b", acceptance_digest="a", scope="s", environment="e", checks_digest="c")
    outcome = dict(case_id="one", outcome="succeeded", first_pass=True, repair_rounds=0, **shared)
    data = {
        "cases": [dict(id="one", workflow="feature", **shared)],
        "outcomes": [outcome | {"system": name} for name in ("aegisflow", "ai-office")],
        "runs": [
            dict(run_id="1", case_id="one", system="aegisflow", kind="attempt", tokens=50),
            dict(run_id="2", case_id="one", system="ai-office", kind="attempt", tokens=None),
        ],
    }
    (root / "cohort.json").write_text(json.dumps(data))
    lines = [
        {"kind": "source", "name": "office", "cached_in_input": True, "checks_digest": "c"},
        {
            "kind": "request",
            "id": "R",
            "workflow": "feature",
            "outcome": "succeeded",
            "first_pass": True,
            "repair_rounds": 0,
            "equivalence": None,
        },
        {
            "kind": "run",
            "id": "1",
            "request_id": "R",
            "task_request_id": None,
            "stage": "build",
            "status": "done",
            "input_tokens": None,
            "output_tokens": 5,
        },
    ]
    (root / "office.ndjson").write_text("\n".join(json.dumps(line) for line in lines))
    return root / "office.ndjson", root / "cohort.json"


def test_refusals_print_a_code_and_never_the_input(engine, db, root, database_url):
    marker = "marker" + os.urandom(8).hex()
    item = s.scored(s.case_of(root), s.subject(), case_id=marker)
    (root / "results.json").write_text(json.dumps({"runs": [item]}))
    result = run("import_command", root, database_url, "--root", str(root), "--results", "results.json")
    assert (result.returncode, result.stdout, result.stderr) == (2, "", "unknown_case\n")
    (root / "results.json").write_text(json.dumps({"runs": [item | {marker: marker}]}))
    result = run("import_command", root, database_url, "--root", str(root), "--results", "results.json")
    assert (result.returncode, result.stdout, result.stderr) == (2, "", "invalid_input\n")
    assert s.count(engine, t.evaluation_run) == 0


def test_damaged_holdout_is_refused_without_its_text(engine, db, root, database_url):
    case = s.case_of(root, "holdout").case
    marker = "marker" + os.urandom(8).hex()
    (root / "evals/oracles" / case.id / f"{case.version}.yaml").write_text("code: [" + marker)
    result = run("import_command", root, database_url, "--root", str(root), "--contract")
    assert (result.returncode, result.stdout, result.stderr) == (2, "", "invalid_index\n")
