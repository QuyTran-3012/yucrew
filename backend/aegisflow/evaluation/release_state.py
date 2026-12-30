"""Đọc CLI, image, nền tảng và commit đang chạy rồi hỏi evaluate_release."""

import functools
import platform
from pathlib import Path

from sqlalchemy import Connection, select

from aegisflow.contracts.base import Contract
from aegisflow.db.tables import runtime_profile
from aegisflow.delivery.git import GitFailed, run_git
from aegisflow.evaluation.release import (
    Approval,
    Current,
    Matrix,
    Profile,
    ReleaseDecision,
    evaluate_release,
)
from aegisflow.evaluation.store import latest_receipt, latest_runs, release_receipts


class Readiness(Contract):
    dependencies: dict[str, bool]
    capabilities: dict[str, Approval]


class Host(Contract):
    profile: Profile
    commit: str | None


class ReleaseState(Contract):
    commit: str | None
    image_digest: str | None
    clis: dict[str, str]
    decision: ReleaseDecision
    missing: tuple[str, ...]
    receipt_ids: tuple[str, ...]


def host_profile() -> Profile:
    if platform.system() == "Windows":
        return "windows"
    return "wsl" if "microsoft" in platform.release().lower() else "linux"


@functools.cache
def installed_host(root: Path) -> Host:
    """Commit của bản đang chạy; None khi cây có sửa đổi hoặc không đọc được, vì khi đó chưa biết."""
    try:
        dirty = run_git(root, "--no-optional-locks", "status", "--porcelain", "--untracked-files=no")
        commit = run_git(root, "rev-parse", "HEAD").decode("ascii").strip()
    except GitFailed:
        return Host(profile=host_profile(), commit=None)
    return Host(profile=host_profile(), commit=None if dirty else commit)


def _runtime(conn: Connection) -> tuple[dict[str, str], str | None]:
    """CLI đang bật và image đã chứng nhận cùng chúng; hai image khác nhau là chưa biết."""
    table = runtime_profile.c
    rows = conn.execute(
        select(table.cli, table.cli_version, table.report).where(table.status == "enabled").order_by(table.id)
    ).all()
    images = {((row.report or {}).get("environment") or {}).get("sandbox_image") for row in rows}
    image = images.pop() if len(images) == 1 else None
    return {row.cli: row.cli_version for row in rows}, image or None


def read_state(conn: Connection, matrix: Matrix, profile: Profile, commit: str | None) -> ReleaseState:
    clis, image = _runtime(conn)
    unknown = tuple(
        f"current:{name}"
        for name, value in (("commit", commit), ("image", image), ("cli", clis))
        if not value
    )
    # Thiếu một dữ kiện hiện tại thì không so được biên nhận nào: mọi mã là chưa đo.
    stored = () if unknown else release_receipts(conn, commit)
    current = Current(
        profile=profile,
        commit=commit or "unknown",
        image_digest=image or "unknown",
        clis=clis or {"unknown": "unknown"},
    )
    saved = latest_receipt(conn, "readiness", profile=profile, commit=commit) if commit else None
    ready = Readiness.model_validate(saved.payload) if saved else Readiness(dependencies={}, capabilities={})
    decision = evaluate_release(
        profile,
        matrix,
        tuple(item for _, item in stored),
        current,
        dependencies={k: v for k, v in ready.dependencies.items() if k in matrix.dependencies[profile]},
        capabilities={k: v for k, v in ready.capabilities.items() if k in matrix.capabilities[profile]},
    )
    used = tuple(key for key, item in stored if (item.commit, item.profile) == (commit, profile))
    return ReleaseState(
        commit=commit,
        image_digest=image,
        clis=clis,
        decision=decision,
        missing=(*unknown, *decision.missing),
        receipt_ids=(*used, *((saved.id,) if saved else ())),
    )


def subject_evidence(conn: Connection, version: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """ID kết quả mới nhất của version và mã của những kết quả bị chặn."""
    rows = latest_runs(conn, subject=version)
    blocked = tuple(
        f"evaluation:{row.case_id}/{row.case_version}:{row.evidence_kind}"
        for row in rows
        if row.verdict == "blocked"
    )
    return tuple(row.id for row in rows), blocked


def registry_evidence(conn: Connection, version: str) -> tuple[tuple[str, ...], str | None]:
    """Registry không cho xác nhận bỏ qua lượt hỏng hoặc chưa đủ."""
    rows = latest_runs(conn, subject=version)
    code = (
        "evaluation_missing"
        if not rows
        else "evaluation_failed"
        if any(row.verdict != "passed" for row in rows)
        else None
    )
    return tuple(row.id for row in rows), code
