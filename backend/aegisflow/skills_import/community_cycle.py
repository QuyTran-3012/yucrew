"""Chạy tìm bài viết dưới lease riêng của phiếu."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from sqlalchemy import Engine, select, update

from aegisflow.db.tables import skill_search as s
from aegisflow.runtime.docker import Docker
from aegisflow.skills_import.community_runner import CommunityResult, run


def process(
    engine: Engine, data_dir: Path, docker: Docker | None, worker: str, stop, lease: timedelta
) -> bool:
    if stop():
        return False
    now = lambda: datetime.now(UTC)  # noqa: E731
    owner = f"{worker}:{uuid4().hex}"
    with engine.begin() as db:
        row = (
            db.execute(
                select(s)
                .where(
                    s.c.community["state"].astext == "running",
                    (s.c.community_expires_at.is_(None) | (s.c.community_expires_at <= now())),
                )
                .order_by(s.c.updated_at, s.c.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            .mappings()
            .first()
        )
        if row is None:
            return False
        if row["community_attempts"] >= 2:
            db.execute(
                update(s)
                .where(s.c.id == row["id"])
                .values(
                    community={"state": "failed", "code": "interrupted", "items": []},
                    community_owner=None,
                    community_expires_at=None,
                    revision=s.c.revision + 1,
                    updated_at=now(),
                )
            )
            return True
        fence = row["community_fence"] + 1
        db.execute(
            update(s)
            .where(s.c.id == row["id"])
            .values(
                community_owner=owner,
                community_expires_at=now() + lease,
                community_fence=fence,
                community_attempts=s.c.community_attempts + 1,
            )
        )
    identity = row["id"]
    ticket = row["ticket"] or {}
    candidate = next((c for c in row["candidates"] if c["id"] == ticket.get("candidateId")), None)
    cancelled, done = Event(), Event()

    def owned():
        return (
            (s.c.id == identity)
            & (s.c.community_owner == owner)
            & (s.c.community_fence == fence)
            & (s.c.community_expires_at > now())
            & (s.c.community["state"].astext == "running")
        )

    def watch():
        while not done.wait(min(1, lease.total_seconds() / 3)):
            if stop():
                cancelled.set()
                return
            try:
                with engine.begin() as db:
                    renewed = db.execute(
                        update(s).where(owned()).values(community_expires_at=now() + lease).returning(s.c.id)
                    ).first()
                if not renewed:
                    cancelled.set()
                    return
            except Exception:
                cancelled.set()
                return

    if stop():
        cancelled.set()
    thread = Thread(target=watch, daemon=True)
    thread.start()
    try:
        if docker is None or candidate is None:
            result = CommunityResult(code="unavailable")
        else:
            source = candidate["source"]
            result = run(
                docker,
                candidate["name"],
                source["owner"] + "/" + source["repo"],
                data_dir=data_dir,
                stop=cancelled,
            )
    finally:
        done.set()
        thread.join()
    if stop() or cancelled.is_set():
        return True
    with engine.begin() as db:
        db.execute(
            update(s)
            .where(owned())
            .values(
                community={
                    "state": "ready" if result.code == "ok" else "failed",
                    "code": None if result.code == "ok" else result.code,
                    "items": [item.model_dump(mode="json") for item in result.items],
                },
                community_owner=None,
                community_expires_at=None,
                revision=s.c.revision + 1,
                updated_at=now(),
            )
        )
    return True
