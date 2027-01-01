"""Mỗi lượt chỉ gửi một hiệu ứng; kết quả mơ hồ chỉ được đối soát."""

import hashlib
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import DateTime, Engine, cast, exists, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.bootstrap.binding import OPERATIONS, Target, seed
from aegisflow.db import tables as t
from aegisflow.delivery import github_bootstrap as gh
from aegisflow.delivery.credentials import CredentialRejected, token_file
from aegisflow.delivery.github_api import GitHubClient, GitHubFailed
from aegisflow.delivery.locks import repository_lock

intents, operations = t.bootstrap_intent, t.bootstrap_operation


def _paused(conn) -> bool:
    return bool(conn.scalar(select(t.service_state.c.paused).limit(1)))


def _save(
    engine: Engine,
    ident: str,
    kind: str | None = None,
    *,
    status: str | None = None,
    code: str | None = None,
    operation: str | None = None,
    receipt=None,
) -> None:
    with engine.begin() as conn:
        conn.execute(select(intents.c.id).where(intents.c.id == ident).with_for_update()).one()
        if status is not None:
            conn.execute(update(intents).where(intents.c.id == ident).values(status=status, stop_code=code))
        if kind is not None:
            conn.execute(
                update(operations)
                .where(
                    operations.c.intent_id == ident,
                    operations.c.kind == kind,
                    operations.c.status != "confirmed",
                )
                .values(
                    status=operation,
                    receipt=receipt,
                    settled_at=func.clock_timestamp() if operation in ("confirmed", "failed") else None,
                )
            )


def _matches(repo: gh.Repository, target: Target, marker: str) -> bool:
    return (
        repo.full_name == f"{target.owner}/{target.name}"
        and repo.visibility == target.visibility
        and repo.description is not None
        and repo.description.endswith(marker)
    )


def _defer(engine: Engine, row, kind: str, receipt: dict, now: datetime, *, lost: bool) -> None:
    misses = receipt.get("misses", 0) + int(lost)
    if misses >= 3:
        _save(engine, row.id, status="stopped", code="create_lost" if kind == OPERATIONS[0] else "seed_lost")
    else:
        _save(
            engine,
            row.id,
            kind,
            operation="unknown",
            receipt={"misses": misses, "retry_at": (now + timedelta(seconds=30)).isoformat()},
        )


def _step(
    engine: Engine, row, client: GitHubClient, target: Target, content: bytes, now: datetime, *, enabled: bool
) -> None:
    with engine.connect() as conn:
        if _paused(conn):
            return
        ops = {op.kind: op for op in conn.execute(select(operations).where(operations.c.intent_id == row.id))}
    repo_op = ops.get(OPERATIONS[0])
    kind = OPERATIONS[0] if repo_op is None or repo_op.status != "confirmed" else OPERATIONS[1]
    op = ops.get(kind)
    receipt: dict[str, Any] = (op.receipt or {}) if op else {}
    if receipt.get("retry_at") and datetime.fromisoformat(receipt["retry_at"]) > now:
        return
    marker = f"aegisflow:{row.id}"
    if kind == OPERATIONS[1]:
        assert repo_op is not None
        repo_receipt = repo_op.receipt
        try:
            repo = gh.repository(client, target, repo_receipt["repository_id"])
        except GitHubFailed as error:
            if error.code == "not_found":
                _save(engine, row.id, status="stopped", code="repository_changed")
                return
            raise
        if not _matches(repo, target, marker) or repo.id != repo_receipt["repository_id"]:
            _save(engine, row.id, status="stopped", code="repository_changed")
            return
        if op is not None and op.status == "confirmed":
            _finish(engine, row.id, target, marker, repo, repo_receipt["repository_id"])
            return
        try:
            history = gh.commits(client, target)
        except GitHubFailed as error:
            if error.code != "not_found":
                raise
            # Repo không trống mà thiếu nhánh đích: lịch sử đó không phải của ta.
            _save(engine, row.id, status="stopped", code="seed_conflict")
            return
        actual = gh.file_bytes(client, target, row.seed_path)
        if history or actual is not None:
            if (
                op is not None
                and op.status in ("intended", "unknown")
                and len(history) == 1
                and actual == content
            ):
                _save(engine, row.id, kind, operation="confirmed", receipt={"commit_sha": history[0]})
                repo = gh.repository(client, target, repo_receipt["repository_id"])
                _finish(engine, row.id, target, marker, repo, repo_receipt["repository_id"])
            else:
                _save(engine, row.id, status="stopped", code="seed_conflict")
            return
        if op is not None and op.status in ("intended", "unknown"):
            _defer(engine, row, kind, receipt, now, lost=True)
            return
    elif op is not None and op.status in ("intended", "unknown"):
        try:
            repo = gh.repository(client, target)
        except GitHubFailed as error:
            if error.code != "not_found":
                raise
            _defer(engine, row, kind, receipt, now, lost=True)
            return
        _adopt(engine, row.id, target, marker, repo)
        return

    # Chỉ đọc, nên hỏi trước khi ghi ý định: lỗi ở đây chưa để lại điều gì phải đối soát.
    signed_in = gh.login(client) if kind == OPERATIONS[0] else ""
    # Không đọc file hoặc gọi mạng trong giao dịch giữ khóa hàng.
    with engine.begin() as conn:
        current = conn.execute(select(intents).where(intents.c.id == row.id).with_for_update()).one()
        clock = now
        if not enabled or _paused(conn) or current.status not in ("agreed", "active"):
            return
        conn.execute(update(intents).where(intents.c.id == row.id).values(status="active", stop_code=None))
        if op is None:
            conn.execute(insert(operations).values(intent_id=row.id, kind=kind, status="intended"))
        else:
            conn.execute(
                update(operations)
                .where(operations.c.intent_id == row.id, operations.c.kind == kind)
                .values(status="intended", receipt=None)
            )
    try:
        if kind == OPERATIONS[0]:
            repo = gh.create_repository(client, target, marker, signed_in)
            _adopt(engine, row.id, target, marker, repo)
        else:
            assert repo_op is not None
            sha = gh.create_seed(client, target, row.seed_path, content)
            _save(engine, row.id, kind, operation="confirmed", receipt={"commit_sha": sha})
            repo = gh.repository(client, target, repo_op.receipt["repository_id"])
            _finish(engine, row.id, target, marker, repo, repo_op.receipt["repository_id"])
    except GitHubFailed as error:
        if error.code == "rate_limited":
            _save(
                engine,
                row.id,
                kind,
                operation="failed",
                receipt={
                    "retry_at": (clock + timedelta(seconds=max(1, error.retry_after or 30))).isoformat()
                },
            )
        elif error.code in ("auth_failed", "forbidden"):
            _save(engine, row.id, status="stopped", code="auth_failed")
        elif error.code == "not_found" and kind == OPERATIONS[0]:
            _save(engine, row.id, status="stopped", code="target_refused")
        elif error.code in ("invalid", "already_exists") and kind == OPERATIONS[0]:
            try:
                repo = gh.repository(client, target)
            except GitHubFailed as lookup:
                if lookup.code == "not_found":
                    _save(engine, row.id, status="stopped", code="target_refused")
                else:
                    _save(engine, row.id, kind, operation="unknown", receipt={})
            else:
                _adopt(engine, row.id, target, marker, repo)
        else:
            _save(engine, row.id, kind, operation="unknown", receipt={})


def _finish(
    engine: Engine, ident: str, target: Target, marker: str, repo: gh.Repository, expected_id: int
) -> None:
    code = None
    if not _matches(repo, target, marker) or repo.id != expected_id:
        code = "repository_changed"
    elif repo.default_branch != target.branch:
        code = "branch_mismatch"
    _save(engine, ident, status="done" if code is None else "stopped", code=code)


def _adopt(engine: Engine, ident: str, target: Target, marker: str, repo: gh.Repository) -> None:
    if not _matches(repo, target, marker):
        _save(engine, ident, status="stopped", code="name_conflict")
    else:
        _save(
            engine,
            ident,
            OPERATIONS[0],
            operation="confirmed",
            receipt={
                "repository_id": repo.id,
                "full_name": repo.full_name,
                "default_branch": repo.default_branch,
            },
        )


def run_bootstrap(
    engine: Engine,
    *,
    enabled: bool,
    data_dir: Path,
    github_for: Callable[[Path], GitHubClient],
    now: datetime | None = None,
    waiting: dict[str, datetime] | None = None,
) -> bool:
    """True chỉ khi có tiến triển: vòng gọi lặp lại ngay, nên lỗi và việc phải chờ trả False.

    `waiting` giữ hạn thử lại của lần đọc lỗi, trong bộ nhớ của tiến trình gọi.
    """
    from aegisflow.admin.owner import OwnerError
    from aegisflow.delivery.credentials import token_modified_at
    from aegisflow.delivery.github_token import BOOTSTRAP_OWNER
    from aegisflow.delivery.token_lock import profile_lock

    token_time = token_modified_at(data_dir, "bootstrap")
    with engine.begin() as conn:
        saved = (
            conn.execute(
                select(t.bootstrap_token).where(t.bootstrap_token.c.id == "bootstrap").with_for_update()
            )
            .mappings()
            .one_or_none()
        )
        if saved is None and token_time is not None:
            conn.execute(
                pg_insert(t.bootstrap_token)
                .values(id="bootstrap", stored=True, stored_at=None, result_code="not_checked", revision=1)
                .on_conflict_do_nothing(index_elements=[t.bootstrap_token.c.id])
            )
            saved = (
                conn.execute(
                    select(t.bootstrap_token).where(t.bootstrap_token.c.id == "bootstrap").with_for_update()
                )
                .mappings()
                .one()
            )
        elif saved is not None and saved["stored"] != (token_time is not None):
            conn.execute(
                update(t.bootstrap_token)
                .where(t.bootstrap_token.c.id == "bootstrap")
                .values(
                    stored=token_time is not None,
                    stored_at=None if token_time is None else saved["stored_at"],
                    result_code="not_checked" if token_time is not None else "removed",
                    revision=t.bootstrap_token.c.revision + 1,
                )
            )
    if not enabled:
        return False
    waiting = {} if waiting is None else waiting
    with engine.connect() as conn:
        if _paused(conn):
            return False
        delayed = exists(
            select(1).where(
                operations.c.intent_id == intents.c.id,
                operations.c.status != "confirmed",
                cast(operations.c.receipt["retry_at"].astext, DateTime(timezone=True))
                > (now if now is not None else func.clock_timestamp()),
            )
        )
        ids = conn.scalars(
            select(intents.c.id)
            .where(
                intents.c.status.in_(("agreed", "active")),
                ~delayed,
            )
            .order_by(intents.c.created_at, intents.c.id)
        ).all()
    for ident in ids:
        with repository_lock(engine, f"bootstrap:{ident}") as locked:
            if not locked:
                continue
            with engine.begin() as conn:
                row = conn.execute(select(intents).where(intents.c.id == ident).with_for_update()).one()
                clock = now if now is not None else conn.execute(select(func.clock_timestamp())).scalar_one()
                if _paused(conn) or row.status not in ("agreed", "active"):
                    continue
                if ident in waiting and waiting[ident] > clock:
                    continue
                ops = conn.execute(select(operations).where(operations.c.intent_id == ident)).all()
                pending = next((op for op in ops if op.status != "confirmed"), None)
                if pending and (pending.receipt or {}).get("retry_at"):
                    if datetime.fromisoformat(pending.receipt["retry_at"]) > clock:
                        continue
            try:
                with profile_lock(engine, BOOTSTRAP_OWNER, "bootstrap", wait=True):
                    token = token_file(data_dir, "bootstrap")
                    with engine.begin() as conn:
                        conn.execute(
                            update(t.bootstrap_token)
                            .where(
                                t.bootstrap_token.c.id == "bootstrap", t.bootstrap_token.c.stored.is_(True)
                            )
                            .values(last_used_at=func.clock_timestamp())
                        )
                    target = Target(
                        owner=row.owner_login,
                        name=row.name,
                        visibility=row.visibility,
                        branch=row.default_branch,
                    )
                    try:
                        path, text = seed(target, None)
                        content = text.encode()
                        digest = hashlib.sha256(content).hexdigest()
                        if (
                            path != row.seed_path
                            or digest != row.seed_digest
                            or len(content) != row.seed_size
                            or set(row.allowed_operations) != set(OPERATIONS)
                            or len(row.allowed_operations) != len(OPERATIONS)
                        ):
                            raise ValueError
                    except ValueError:
                        _save(engine, ident, status="stopped", code="consent_changed")
                        return True
                    _step(engine, row, github_for(token), target, content, clock, enabled=enabled)
            except OwnerError:
                continue
            except CredentialRejected:
                if row.stop_code != "credential_missing":
                    _save(engine, ident, status=row.status, code="credential_missing")
                continue
            except GitHubFailed as error:
                if error.code in ("auth_failed", "forbidden"):
                    _save(engine, ident, status="stopped", code="auth_failed")
                else:
                    waiting[ident] = clock + timedelta(seconds=max(30, error.retry_after or 0))
                    continue
            waiting.pop(ident, None)
            return True
    return False
