"""Nhập kết quả ca và biên nhận: `python -m aegisflow.evaluation.import_command`.

Kết luận luôn được tính lại từ assertion và evidence, không nhận điểm khai sẵn.
Đầu ra chỉ có số đếm hoặc mã lỗi. Mã thoát: 0 xong, 2 đầu vào bị từ chối.
"""

import argparse
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime
from sqlalchemy import Connection, Engine, insert

from aegisflow.contracts.base import Contract, Sha256
from aegisflow.db.engine import make_engine
from aegisflow.db.tables import audit_log
from aegisflow.delivery.decision import MAX_EXPORT_BYTES, ExportRejected, read_export
from aegisflow.evaluation import cohort, store
from aegisflow.evaluation.benchmark import Evidence, Run, ScorePlan, load_rubric, score
from aegisflow.evaluation.cases import CaseError, CaseVersion, load_cases, load_oracle, score_case
from aegisflow.evaluation.contract_runner import run_contract_case
from aegisflow.evaluation.office import summarize_office
from aegisflow.evaluation.release import Current, Facts, Receipt, load_matrix, receipt_from_junit
from aegisflow.evaluation.release_command import read_junit_file
from aegisflow.evaluation.release_state import Readiness
from aegisflow.evaluation.subject import PRODUCT_ROOT, Subject, load_installed
from aegisflow.orchestration.registry import Registry, load_registry
from aegisflow.settings import Settings

SYSTEMS = ("aegisflow", "ai-office")
_MAX_JSON = 16 * 1024 * 1024
_RUBRIC = re.compile(r"[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*")


class ScoredRun(Contract):
    case_id: str
    case_version: str
    case_digest: Sha256
    subject: Subject
    evidence_kind: Literal["contract", "simulated", "live"]
    workflow: str
    rubric_version: str
    run: Run
    evidence: tuple[Evidence, ...]
    plan: ScorePlan
    when: AwareDatetime
    origin: store.Origin | None = None


class Results(Contract):
    runs: tuple[ScoredRun, ...]


class CohortInput(Contract):
    cases: tuple[cohort.Case, ...]
    outcomes: tuple[cohort.CaseOutcome, ...]
    runs: tuple[cohort.CohortRun, ...]


class ReleaseInput(Contract):
    current: Current
    receipts: tuple[Receipt, ...]
    readiness: Readiness


class Batch(Contract):
    runs: tuple[store.NewRun, ...] = ()
    contract_runs: tuple[store.NewRun, ...] = ()
    release: ReleaseInput | None = None
    office: dict | None = None


def _json(path: Path) -> dict:
    with path.open("rb") as stream:
        data = stream.read(_MAX_JSON + 1)
    if len(data) > _MAX_JSON:
        raise store.StoreError("file_too_large")
    return json.loads(data)


def _past(when: datetime) -> None:
    if when > datetime.now(UTC):
        raise store.StoreError("time_in_future")


def score_runs(path: Path, root: Path, registry: Registry) -> tuple[store.NewRun, ...]:
    cases = {(c.case.id, c.case.version): c for c in load_cases(root).cases}
    result = []
    for item in Results.model_validate(_json(path)).runs:
        case = cases.get((item.case_id, item.case_version))
        if case is None:
            raise store.StoreError("unknown_case")
        if case.digest != item.case_digest:
            raise store.StoreError("case_changed")
        if item.run.case_version != item.case_version:
            raise store.StoreError("case_version_mismatch")
        if item.origin is not None and item.origin.attempt_id != item.run.attempt:
            raise store.StoreError("attempt_mismatch")
        if item.workflow not in registry.workflows or case.case.workflow not in (None, item.workflow):
            raise store.StoreError("unknown_workflow")
        if any(stage.stage not in registry.stages for stage in item.plan.stages):
            raise store.StoreError("unknown_stage")
        if not _RUBRIC.fullmatch(item.rubric_version):
            raise store.StoreError("unknown_rubric")
        _past(item.when)
        rubric = load_rubric(root / "evals/rubrics" / f"{item.rubric_version}.yaml")
        card = score(item.run, rubric, item.evidence, item.plan)
        result.append(
            _new(
                case,
                item.subject,
                item.evidence_kind,
                item.when,
                workflow=item.workflow,
                rubric_version=item.rubric_version,
                scorecard=card,
                verdict=card.verdict,
                origin=item.origin,
            )
        )
    return tuple(result)


def _new(case: CaseVersion, subject: Subject, kind: str, when: datetime, **values) -> store.NewRun:
    return store.NewRun.model_validate(
        dict(
            case_id=case.case.id,
            case_version=case.case.version,
            case_digest=case.digest,
            split=case.case.split,
            subject=subject,
            evidence_kind=kind,
            recorded_at=when,
            **values,
        )
    )


def run_contract_cases(root: Path, registry: Registry, subject: Subject) -> tuple[store.NewRun, ...]:
    result = []
    for case in load_cases(root).cases:
        if case.case.evidence_kind != "contract":
            continue
        outcome = score_case(run_contract_case(case, registry), load_oracle(case))
        result.append(
            _new(
                case,
                subject,
                "contract",
                datetime.now(UTC),
                workflow=case.case.workflow,
                verdict="passed" if outcome.passed else "failed",
                reason=outcome.reason,
            )
        )
    return tuple(result)


def read_release(path: Path, root: Path) -> ReleaseInput:
    """Cùng định dạng file dữ kiện với `python -m aegisflow.evaluation.release`."""
    data = _json(path)
    receipts = []
    for item in data["receipts"]:
        fields = dict(item)
        content = read_junit_file(path.parent, fields.pop("junit"))
        receipts.append(receipt_from_junit(content, Facts.model_validate(fields)))
        _past(receipts[-1].when)
    current = Current.model_validate(data["current"])
    ready = Readiness(dependencies=data["dependencies"], capabilities=data["capabilities"])
    matrix = load_matrix(root / "evals/release/matrix.yaml")
    if set(ready.dependencies) - set(matrix.dependencies[current.profile]) or set(ready.capabilities) - set(
        matrix.capabilities[current.profile]
    ):
        raise store.StoreError("unknown_name")
    return ReleaseInput(current=current, receipts=tuple(receipts), readiness=ready)


def read_office(export: Path, pairs: Path) -> dict:
    with export.open("rb") as stream:
        data = stream.read(MAX_EXPORT_BYTES + 1)
    given = CohortInput.model_validate(_json(pairs))
    grouped = cohort.pair_runs(given.cases, given.outcomes, given.runs, SYSTEMS)
    return summarize_office(read_export(data), grouped).model_dump(mode="json")


def _same_as_latest(conn: Connection, item: store.NewRun) -> bool:
    """Ca hợp đồng chạy lại cho cùng kết quả thì không thêm hàng."""
    rows = store.latest_runs(conn, subject=item.subject.version, case=(item.case_id, item.case_version))
    return any(
        (row.evidence_kind, row.case_digest, row.verdict, row.reason)
        == (item.evidence_kind, item.case_digest, item.verdict, item.reason)
        for row in rows
    )


def save(engine: Engine, batch: Batch) -> tuple[int, int]:
    """Ghi tất cả hoặc không ghi gì; trả số hàng mới và số hàng đã có."""
    with engine.begin() as conn:
        store.import_lock(conn)
        added = [store.save_run(conn, item) for item in batch.runs]
        added += [
            not _same_as_latest(conn, item) and store.save_run(conn, item) for item in batch.contract_runs
        ]
        if batch.release is not None:
            added += [
                store.save_receipt(
                    conn, "release", item.model_dump(mode="json"), profile=item.profile, commit=item.commit
                )
                for item in batch.release.receipts
            ]
            added.append(
                store.save_receipt(
                    conn,
                    "readiness",
                    batch.release.readiness.model_dump(mode="json"),
                    profile=batch.release.current.profile,
                    commit=batch.release.current.commit,
                )
            )
        if batch.office is not None:
            added.append(store.save_receipt(conn, "office", batch.office))
        if any(added):
            conn.execute(insert(audit_log).values(action="evaluation.import", detail={"added": sum(added)}))
    return sum(added), len(added) - sum(added)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=PRODUCT_ROOT, help="directory that holds evals/")
    parser.add_argument("--contract", action="store_true", help="run every contract case and store results")
    parser.add_argument("--results", type=Path, help="JSON file with scored runs")
    parser.add_argument("--facts", type=Path, help="JSON facts file with JUnit receipts")
    parser.add_argument("--office", type=Path, help="AI Office NDJSON export, needs --cohort")
    parser.add_argument("--cohort", type=Path, help="JSON file with paired cases")
    args = parser.parse_args()
    if (args.office is None) != (args.cohort is None):
        parser.error("--office and --cohort go together")
    if not (args.contract or args.results or args.facts or args.office):
        parser.error("nothing to import")
    try:
        settings = Settings.from_env(os.environ)
        registry = load_registry(PRODUCT_ROOT)
        batch = Batch(
            runs=score_runs(args.results, args.root, registry) if args.results else (),
            contract_runs=run_contract_cases(args.root, registry, load_installed(settings))
            if args.contract
            else (),
            release=read_release(args.facts, args.root) if args.facts else None,
            office=read_office(args.office, args.cohort) if args.office else None,
        )
        engine = make_engine(settings.database_url)
        try:
            added, unchanged = save(engine, batch)
        finally:
            engine.dispose()
    except (store.StoreError, CaseError, ExportRejected) as error:
        print(getattr(error, "code", None) or str(error), file=sys.stderr)
        return 2
    except Exception:  # Lỗi khác có thể chứa nội dung file.
        print("invalid_input", file=sys.stderr)
        return 2
    print(f"added={added} unchanged={unchanged}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
