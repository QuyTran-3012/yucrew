"""Vòng tìm skill có lease, không giữ giao dịch khi truy cập mạng."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from uuid import uuid4

from sqlalchemy import Engine, select, update

from aegisflow.api.blobs import BlobStore, lock_blobs
from aegisflow.db.tables import skill_search
from aegisflow.skills_import import store
from aegisflow.skills_import.find import find_link, find_need
from aegisflow.skills_import.links import ImportFailure
from aegisflow.skills_import.remote import Remote

TTL = timedelta(seconds=45)


class _Stopped(Exception):
    pass


class SkillSearchCycle:
    def __init__(
        self,
        engine: Engine,
        worker_id: str,
        blobs: BlobStore,
        *,
        lease: timedelta = TTL,
        registry=None,
        config=None,
        call=None,
        defaults=None,
        budget=None,
        bundle=None,
        docker=None,
    ):
        self.engine = engine
        self.worker_id = worker_id
        self.blobs = blobs
        self.lease = lease
        self.registry, self.config, self.call, self.defaults = registry, config, call, defaults
        if budget is None:
            from aegisflow.usage.policy import BudgetPolicy

            budget = BudgetPolicy()
        self.budget = budget
        self.bundle = bundle
        self.docker = docker

    def run(self, stop: Callable[[], bool] = lambda: False) -> bool:
        now = lambda: datetime.now(UTC)  # noqa: E731
        owner = f"{self.worker_id}:{uuid4().hex}"
        with self.engine.begin() as db:
            row = store.claim_delivery(db, owner, now(), self.lease)
            delivery = row is not None
            if row is None:
                row = store.claim(db, owner, now(), self.lease)
        if row is None:
            from aegisflow.skills_import.community_cycle import process

            if process(self.engine, self.blobs.root, self.docker, self.worker_id, stop, self.lease):
                return True
            from aegisflow.skills_import.read import reconcile_failed

            reconcile_failed(self.engine)
            return False
        search_id, fence = row["id"], row["claim_count"]
        ended = Event()
        lost = Event()

        def renew() -> None:
            while not ended.wait(self.lease.total_seconds() / 3):
                try:
                    with self.engine.begin() as db:
                        owned = (
                            store.owned_delivery(search_id, owner, now(), fence)
                            if delivery
                            else store._owned(search_id, owner, now(), fence)
                        )
                        renewed = db.execute(
                            update(skill_search)
                            .where(owned)
                            .values(claim_expires_at=now() + self.lease)
                            .returning(skill_search.c.id)
                        ).first()
                        if not renewed:
                            lost.set()
                            return
                except Exception:
                    lost.set()
                    return

        def valid() -> bool:
            if stop() or lost.is_set():
                return False
            with self.engine.connect() as db:
                return (
                    db.scalar(
                        select(skill_search.c.id).where(
                            store.owned_delivery(search_id, owner, now(), fence)
                            if delivery
                            else store._owned(search_id, owner, now(), fence)
                        )
                    )
                    is not None
                )

        class CheckedRemote(Remote):
            async def _read(self, *args, **kwargs):
                if not valid():
                    raise _Stopped()
                return await super()._read(*args, **kwargs)

        async def fetch():
            async with CheckedRemote() as remote:
                data = row["input"]
                if data["kind"] == "link":
                    return await find_link(remote, data["url"])
                return await find_need(remote, data["text"])

        heartbeat = Thread(target=renew, daemon=True)
        heartbeat.start()
        try:
            try:
                if delivery:
                    from aegisflow.skills_import.delivery import run_delivery

                    run_delivery(self.engine, self.blobs, row, owner, fence, valid)
                    return True
                if row["reading_candidate"] is not None:
                    from aegisflow.context import agent_versions
                    from aegisflow.db import tables
                    from aegisflow.evaluation import pointer
                    from aegisflow.skills_import import read

                    registry, config = self.registry, self.config
                    with self.engine.connect() as conn:
                        version = (
                            agent_versions.effective(conn, self.bundle)
                            if self.bundle is not None
                            else pointer.active_version(conn)
                        )
                        snapshot = (
                            conn.execute(
                                select(tables.agent_snapshot).where(
                                    tables.agent_snapshot.c.version == version
                                )
                            ).first()
                            if version is not None
                            else None
                        )
                    if version is not None:
                        loaded = agent_versions.load(snapshot)
                        registry, config = loaded.registry, loaded.config
                    read.run(
                        self.engine,
                        self.blobs,
                        row,
                        owner,
                        registry,
                        config,
                        self.call,
                        self.defaults,
                        self.budget,
                        valid,
                    )
                    return True
                results = asyncio.run(fetch())
                if not valid():
                    return True
                with self.engine.begin() as db:
                    lock_blobs(db, shared=True)
                    owned = db.execute(
                        select(skill_search.c.id)
                        .where(store._owned(search_id, owner, now(), fence))
                        .with_for_update()
                    ).first()
                    if owned is None or stop() or lost.is_set():
                        return True
                    candidates = []
                    for result in results:
                        digest = self.blobs.write(result.archive)
                        if digest != result.digest:
                            raise ValueError("archive digest mismatch")
                        candidates.append(
                            result.candidate.model_dump(mode="json", by_alias=True)
                            | {
                                "digest": digest,
                                "findings": [
                                    item.model_dump(mode="json", by_alias=True) for item in result.findings
                                ],
                                "parts": [
                                    item.model_dump(mode="json", by_alias=True) for item in result.parts
                                ],
                            }
                        )
                    db.execute(
                        update(skill_search)
                        .where(skill_search.c.id == search_id)
                        .values(candidates=candidates)
                    )
                    if not store.finish(db, search_id, owner, now(), fence):
                        raise _Stopped()
            except ImportFailure as exc:
                if not valid():
                    return True
                code = (
                    exc.code
                    if exc.code
                    in {
                        "link_not_supported",
                        "not_found",
                        "private_repository",
                        "too_large",
                        "unsafe_archive",
                        "rate_limited",
                        "network_error",
                        "nothing_found",
                    }
                    else "network_error"
                )
                with self.engine.begin() as db:
                    store.fail(db, search_id, owner, now(), code, fence)
            except _Stopped:
                pass
        finally:
            ended.set()
            heartbeat.join()
        return True
