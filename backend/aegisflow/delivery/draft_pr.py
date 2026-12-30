"""Ghi ý định trước tác động, nhận lại nhánh và PR sau sự cố."""

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import Connection, Engine, Row, func, select, update
from sqlalchemy.dialects.postgresql import insert

from aegisflow.contracts.base import Contract
from aegisflow.db.tables import external_operation as op
from aegisflow.delivery.github_api import GitHubClient, GitHubFailed, PullInfo
from aegisflow.delivery.locks import repository_lock
from aegisflow.delivery.transport import Remote, Transport, TransportFailed
from aegisflow.orchestration.commit import BASE_MOVED, LeaseLost


class DraftIntent(Contract):
    project_id: str
    request_id: str
    repository_id: str
    github_repo_id: int
    owner: str
    name: str
    branch: str
    base_branch: str
    base_sha: str
    head_sha: str
    title: str
    body: str


class DeliveryReceipt(Contract):
    number: int
    url: str
    head_sha: str
    base_sha: str
    branch: str
    draft: bool


class DeliveryStopped(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class BaseMoved(DeliveryStopped):
    """Nhánh đích đã đổi khi chưa đẩy gì; `tip` là commit mới, đã có trong clone."""

    def __init__(self, tip: str):
        self.tip = tip
        super().__init__(BASE_MOVED)


class DeliveryUnknown(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _record(
    engine: Engine,
    intent: DraftIntent,
    kind: str,
    allowed: Callable[[Connection], bool],
    *,
    status: str | None = None,
    receipt: dict | None = None,
) -> Row[Any]:
    with engine.begin() as conn:
        if not allowed(conn):
            raise LeaseLost("lease_lost")
        key = (
            (op.c.project_id == intent.project_id)
            & (op.c.request_id == intent.request_id)
            & (op.c.kind == kind)
            & (op.c.base_sha == intent.base_sha)
            & (op.c.head_sha == intent.head_sha)
        )
        if status is None:
            previous = conn.execute(
                select(op.c.head_sha)
                .where(
                    op.c.project_id == intent.project_id,
                    op.c.request_id == intent.request_id,
                    op.c.kind == "push",
                    op.c.status == "confirmed",
                )
                .order_by(op.c.created_at.desc(), op.c.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            metadata = {
                k: getattr(intent, k)
                for k in ("repository_id", "github_repo_id", "owner", "name", "branch", "base_branch")
            } | {"expected": previous}
            conn.execute(
                insert(op)
                .values(
                    project_id=intent.project_id,
                    id=uuid4().hex,
                    request_id=intent.request_id,
                    kind=kind,
                    base_sha=intent.base_sha,
                    head_sha=intent.head_sha,
                    status="intended",
                    receipt=metadata,
                )
                .on_conflict_do_nothing()
            )
        row = conn.execute(select(op).where(key).with_for_update()).one()
        if row.status != "confirmed" and (status is not None or row.status == "failed"):
            conn.execute(
                update(op)
                .where(key)
                .values(
                    status=status or "intended",
                    receipt=(row.receipt or {}) | (receipt or {}),
                    settled_at=func.clock_timestamp() if status in ("confirmed", "failed") else None,
                )
            )
        return conn.execute(select(op).where(key)).one()


def _matches(pulls: tuple[PullInfo, ...], metadata: dict) -> tuple[PullInfo, ...]:
    return tuple(
        p
        for p in pulls
        if p.head_repo_id == metadata["github_repo_id"]
        and p.base_ref == metadata["base_branch"]
        and p.head_ref == metadata["branch"]
    )


def _choose(pulls: tuple[PullInfo, ...]) -> PullInfo | None:
    opened = tuple(p for p in pulls if p.state == "open" and not p.merged)
    if len(opened) > 1:
        raise DeliveryStopped("pull_ambiguous")
    if opened:
        return opened[0]
    if pulls:
        raise DeliveryStopped("pull_closed")
    return None


def _receipt(pull: PullInfo, branch: str, base_sha: str) -> dict:
    return DeliveryReceipt(
        number=pull.number,
        url=pull.url,
        head_sha=pull.head_sha,
        base_sha=base_sha,
        branch=branch,
        draft=pull.draft,
    ).model_dump()


def _error(error: GitHubFailed | TransportFailed) -> Exception:
    code = "auth_failed" if error.code == "forbidden" else error.code
    if code in ("remote_moved", "push_refused", "auth_failed", "not_found"):
        return DeliveryStopped(code)
    return DeliveryUnknown(
        code
        if code in ("transport_failed", "rate_limited", "unknown_outcome", "already_exists", "invalid")
        else "unknown_outcome"
    )


def ensure_draft(
    engine: Engine,
    intent: DraftIntent,
    *,
    repo: Path,
    transport: Transport,
    github: GitHubClient,
    allowed: Callable[[Connection], bool],
    sleep: Callable[[float], None] = time.sleep,
) -> DeliveryReceipt:
    with repository_lock(engine, intent.repository_id) as acquired:
        if not acquired:
            raise DeliveryUnknown("repository_busy")
        remote = Remote(owner=intent.owner, name=intent.name)
        row = _record(engine, intent, "push", allowed)
        ref, base = "refs/heads/" + intent.branch, "refs/heads/" + intent.base_branch
        try:
            if github.repository(remote).id != intent.github_repo_id:
                raise DeliveryStopped("not_found")
            refs = transport.ls_remote(repo, remote, (base, ref))
            current = refs.get(ref)
            if current != intent.head_sha:
                expected = row.receipt["expected"]
                # Đã đẩy xong thì base đổi là việc của lần cập nhật PR, không phải lý do bỏ dở.
                tip = refs.get(base)
                if tip != intent.base_sha:
                    if tip is None or row.status == "confirmed" or current not in (None, expected):
                        raise DeliveryStopped("stale_revision")
                    # Tải về trước khi báo: request mới có thể lấy ngay commit này làm base.
                    tip = transport.fetch(repo, remote, intent.base_branch, "refs/aegisflow/remote/base")
                    if tip != intent.base_sha:
                        raise BaseMoved(tip)
                if row.status == "confirmed" or (current is not None and current != expected):
                    raise DeliveryStopped("remote_moved")
                try:
                    transport.push(repo, remote, intent.head_sha, intent.branch, current)
                except TransportFailed as error:
                    try:
                        observed = transport.ls_remote(repo, remote, (ref,)).get(ref)
                    except TransportFailed:
                        raise DeliveryUnknown("unknown_outcome") from None
                    if observed != intent.head_sha:
                        raise _error(error) from None
            _record(engine, intent, "push", allowed, status="confirmed")
        except (GitHubFailed, TransportFailed, DeliveryStopped, DeliveryUnknown) as error:
            failure = _error(error) if isinstance(error, (GitHubFailed, TransportFailed)) else error
            _record(
                engine,
                intent,
                "push",
                allowed,
                status="failed" if isinstance(failure, DeliveryStopped) else "unknown",
            )
            raise failure from None
        row = _record(engine, intent, "pull_request", allowed)
        try:
            pull = _choose(_matches(github.find_pulls(remote, intent.branch), row.receipt))
            adopted = pull is not None
            if pull is None:
                if row.status == "confirmed":
                    raise DeliveryUnknown("unknown_outcome")
                try:
                    pull = github.create_draft(
                        remote,
                        title=intent.title,
                        body=intent.body,
                        head=intent.branch,
                        base=intent.base_branch,
                    )
                except GitHubFailed as error:
                    failure = _error(error)
                    if isinstance(failure, DeliveryStopped):
                        raise failure from None
                    # Một lần hỏi lại sau phản hồi bị mất; không tạo lần thứ hai.
                    found = _matches(github.find_pulls(remote, intent.branch), row.receipt)
                    opened = tuple(p for p in found if p.state == "open" and not p.merged)
                    if len(opened) != 1:
                        raise failure from None
                    pull = opened[0]
                    adopted = True
            for attempt in range(3):
                if pull.head_sha == intent.head_sha:
                    break
                if attempt:
                    sleep(2)
                pull = github.get_pull(remote, pull.number)
            if (
                pull.head_sha != intent.head_sha
                or pull.head_repo_id != intent.github_repo_id
                or pull.head_ref != intent.branch
                or pull.base_ref != intent.base_branch
            ):
                raise DeliveryUnknown("unknown_outcome")
            _choose((pull,))
            if adopted and row.status != "confirmed":
                number = pull.number
                pull = github.update_pull(remote, pull.number, title=intent.title, body=intent.body)
                if (
                    pull.number != number
                    or pull.head_sha != intent.head_sha
                    or pull.head_repo_id != intent.github_repo_id
                    or pull.head_ref != intent.branch
                    or pull.base_ref != intent.base_branch
                ):
                    raise DeliveryUnknown("unknown_outcome")
                _choose((pull,))
            receipt = _receipt(pull, intent.branch, intent.base_sha)
            if row.status == "confirmed" and row.receipt["number"] != pull.number:
                raise DeliveryUnknown("unknown_outcome")
            _record(engine, intent, "pull_request", allowed, status="confirmed", receipt=receipt)
            return DeliveryReceipt.model_validate(receipt)
        except (GitHubFailed, DeliveryStopped, DeliveryUnknown) as error:
            failure = _error(error) if isinstance(error, GitHubFailed) else error
            _record(
                engine,
                intent,
                "pull_request",
                allowed,
                status="failed" if isinstance(failure, DeliveryStopped) else "unknown",
            )
            raise failure from None


def lookup_operation(
    operation: Row[Any],
    *,
    repo_for: Callable[[str], Path],
    transport_for: Callable[[str], Transport],
    github_for: Callable[[str], GitHubClient],
) -> tuple[Literal["confirmed", "failed", "unknown"], dict | None]:
    """Factory nhận repository_id; chỉ đọc remote, không đổi DB hay Git."""
    m = operation.receipt
    if not m or operation.kind not in ("push", "pull_request"):
        return "unknown", m
    remote = Remote(owner=m["owner"], name=m["name"])
    try:
        if operation.kind == "push":
            ref = "refs/heads/" + m["branch"]
            head = (
                transport_for(m["repository_id"])
                .ls_remote(repo_for(m["repository_id"]), remote, (ref,))
                .get(ref)
            )
            if head == operation.head_sha:
                return "confirmed", m
            return ("failed" if head is None or head == m["expected"] else "unknown"), m
        pulls = _matches(github_for(m["repository_id"]).find_pulls(remote, m["branch"]), m)
        opened = tuple(p for p in pulls if p.state == "open" and not p.merged)
        if len(opened) == 1 and opened[0].head_sha == operation.head_sha:
            return "confirmed", m | _receipt(opened[0], m["branch"], operation.base_sha)
        return ("failed" if not pulls else "unknown"), m
    except (GitHubFailed, TransportFailed):
        return "unknown", m
