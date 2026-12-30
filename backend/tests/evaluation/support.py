"""Dữ liệu nhập dùng chung cho test lưu kết quả và API đánh giá."""

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import yaml
from sqlalchemy import func, insert, select

from aegisflow.db import tables as t
from aegisflow.evaluation import import_command
from aegisflow.evaluation.cases import load_cases
from aegisflow.evaluation.release import CODES
from aegisflow.evaluation.release_state import Host
from aegisflow.evaluation.subject import Subject
from aegisflow.orchestration.registry import load_registry

ROOT = Path(__file__).resolve().parents[3]
REGISTRY = load_registry(ROOT)
NOW = datetime(2026, 1, 1, tzinfo=UTC)
COMMIT, IMAGE = "c" * 40, "sha256:" + "d" * 64
PROFILES = ("linux", "wsl", "windows")
CRITERIA = tuple(
    c["id"] for c in yaml.safe_load((ROOT / "evals/rubrics/run-100/1.yaml").read_text())["criteria"]
)
STAGE = next(name for name, stage in REGISTRY.stages.items() if stage.kind == "llm")


def subject(name: str = "a") -> Subject:
    return Subject(
        configuration=name * 64,
        prompts=name * 64,
        skills="1" * 64,
        compiler="2" * 64,
        extractor="1",
        models=(),
    )


def write_matrix(root: Path) -> None:
    entries = [
        {
            "code": code,
            "situation": "Tình huống",
            "profiles": list(PROFILES),
            "required_evidence": "simulated",
            "claims": [{"claim": "Kiểm", "tests": [{"suite": "pytest", "id": f"test_a::{code}"}]}],
        }
        for code in CODES
    ]
    data = {
        "entries": entries,
        "dependencies": {p: ["K12"] for p in PROFILES},
        "capabilities": {p: ["preview"] for p in PROFILES},
    }
    (root / "evals/release/matrix.yaml").write_text(yaml.safe_dump(data))


def corpus(tmp_path: Path) -> Path:
    shutil.copytree(ROOT / "evals", tmp_path / "evals")
    write_matrix(tmp_path)
    return tmp_path


def case_of(root: Path, split: str = "train"):
    return next(c for c in load_cases(root).cases if c.case.split == split and c.case.workflow is None)


def scored(
    case,
    who: Subject,
    *,
    stale=False,
    tokens: int | None = 100,
    failed=(),
    kind="simulated",
    when=NOW,
    **over,
) -> dict:
    """Một lượt đạt 100; `stale` cho một trong mười evidence của tiêu chí 20 điểm thuộc head cũ (98)."""
    names = [(c, f"{c}-{i}") for c in CRITERIA for i in range(10 if c == CRITERIA[2] else 1)]
    old = f"{CRITERIA[2]}-0" if stale else None
    planned = [{"id": n, "criterion": c, "required": True} for c, n in names]
    return {
        "case_id": case.case.id,
        "case_version": case.case.version,
        "case_digest": case.digest,
        "subject": who.model_dump(mode="json"),
        "evidence_kind": kind,
        "workflow": case.case.workflow or "feature",
        "rubric_version": "run-100/1",
        "run": {
            "head": "new",
            "attempt": "attempt",
            "case_version": case.case.version,
            "tokens": tokens,
            "checks_digest": "checks",
            "case_set": "set",
            "assertions": [
                {
                    "id": n,
                    "criterion": c,
                    "stage": STAGE,
                    "status": "failed" if n in failed else "passed",
                    "evidence_id": n,
                }
                for c, n in names
            ],
        },
        "evidence": [
            {
                "id": n,
                "head": "old" if n == old else "new",
                "attempt": "attempt",
                "case_version": case.case.version,
            }
            for _, n in names
        ],
        "plan": {"stages": [{"stage": STAGE, "assertions": planned}]},
        "when": when.isoformat(),
    } | over


def import_runs(engine, root: Path, *runs: dict) -> tuple[int, int]:
    path = root / "results.json"
    path.write_text(json.dumps({"runs": list(runs)}))
    batch = import_command.Batch(runs=import_command.score_runs(path, root, REGISTRY))
    return import_command.save(engine, batch)


def import_release(engine, root: Path, *, skipped=(), when=NOW, commit=COMMIT, ready=True, **over):
    body = "".join(
        f'<testcase classname="test_a" name="{c}">{"<skipped/>" if c in skipped else ""}</testcase>'
        for c in CODES
    )
    (root / "junit.xml").write_text(f"<testsuite>{body}</testsuite>")
    fact = {
        "junit": "junit.xml",
        "suite": "pytest",
        "profile": "linux",
        "commit": commit,
        "cli": "claude",
        "cli_version": "1.0.0",
        "image_digest": IMAGE,
        "os": "linux",
        "evidence": "simulated",
        "when": when.isoformat(),
    } | over
    approval = {"approved": ready, "by": "owner", "when": NOW.isoformat()}
    data = {
        "current": {"profile": "linux", "commit": commit, "image_digest": IMAGE, "clis": {"claude": "1.0.0"}},
        "receipts": [fact],
        "dependencies": {"K12": ready},
        "capabilities": {"preview": approval},
    }
    (root / "facts.json").write_text(json.dumps(data))
    release = import_command.read_release(root / "facts.json", root)
    return import_command.save(engine, import_command.Batch(release=release))


def use(app, root: Path, who: Subject | None, *, commit: str | None = COMMIT) -> None:
    """Cho API đọc bộ ca tạm và coi `who` là bản đang cài."""
    app.state.evals_root = root
    app.state.subject = who
    app.state.release_host = Host(profile="linux", commit=commit)


def enable_cli(engine, *, version="1.0.0", image: str | None = IMAGE) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="claude-linux",
                cli="claude",
                cli_version=version,
                os="linux",
                backend="docker",
                binary_sha256="b" * 64,
                status="enabled",
                report={"environment": {"sandbox_image": image}},
                report_digest="r",
                certified_at=NOW,
                enabled_at=NOW,
            )
        )


def count(engine, table) -> int:
    with engine.connect() as conn:
        return conn.scalar(select(func.count()).select_from(table))
