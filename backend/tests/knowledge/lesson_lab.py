"""Giàn thử bài học: request đã merge và lượt cuối đang giữ lease."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import insert, select, update

from aegisflow.api.artifacts import ArtifactScope
from aegisflow.api.blobs import BlobStore
from aegisflow.api.decisions import request_steps
from aegisflow.db import tables as t
from aegisflow.orchestration import commit
from aegisflow.orchestration.claim import Lease
from tests.orchestration.conftest import REGISTRY

LEARN = REGISTRY.workflows["feature"].final.stages[-1]
MERGE_SHA = "c" * 40


def lesson(text, scope="project"):
    return {"text": text, "scope": scope, "evidence": ["verify"]}


@pytest.fixture
def lab(engine, make_project, make_request, bind_repository, owner, tmp_path):
    """Request đã merge, đang chạy bước cuối; `accept` đi đúng đường chốt stage."""
    store = BlobStore(tmp_path / "store")

    def project():
        return make_project("lessons-" + uuid.uuid4().hex)

    def merged(project_id, *, verification="verified", head="b" * 40, active=True):
        record = uuid.uuid4().hex
        merge = {
            "state": "merged",
            "sha": MERGE_SHA,
            "verification": verification,
            "receipt": {"record_id": record},
        }
        request_id = make_request(project_id, status="merged", base_sha="a" * 40, head_sha=head, merge=merge)
        with engine.begin() as conn:
            conn.execute(
                insert(t.system_record).values(
                    project_id=project_id,
                    id=record,
                    request_id=request_id,
                    kind="merge_receipt",
                    producer="worker",
                    payload={"active": active, "actor_id": owner},
                )
            )
        return request_id

    def running(project_id, request_id, items, proposals=(), version=None):
        at = datetime(2026, 12, 25, tzinfo=UTC)
        run, attempt = uuid.uuid4().hex, uuid.uuid4().hex
        with engine.begin() as conn:
            request = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
            index = next(
                i for i, s in enumerate(request_steps(conn, REGISTRY, request)) if s.stage_id == LEARN
            )
            number = conn.execute(
                select(t.stage_run.c.id).where(t.stage_run.c.request_id == request_id)
            ).all()
            conn.execute(update(t.request).where(t.request.c.id == request_id).values(cursor=index))
            conn.execute(
                insert(t.stage_run).values(
                    project_id=project_id,
                    request_id=request_id,
                    id=run,
                    stage_id=LEARN,
                    scope="request",
                    step_index=index,
                    run_no=len(number) + 1,
                    status="running",
                    revision=1,
                )
            )
            lease = Lease(
                project_id=project_id,
                request_id=request_id,
                run_id=run,
                attempt_id=attempt,
                generation=1,
                policy_epoch=0,
                expires_at=at + timedelta(seconds=45),
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=project_id,
                    request_id=request_id,
                    stage_run_id=run,
                    id=attempt,
                    generation=1,
                    policy_epoch=0,
                    holds_write=True,
                    lease_expires_at=lease.expires_at,
                    started_at=at,
                    subject_version=version,
                )
            )
        output = tmp_path / run
        output.mkdir()
        content = items if isinstance(items, str) else json.dumps({"lessons": items, "proposals": proposals})
        (output / "lessons.json").write_text(content)
        scope = ArtifactScope(
            output_dir=output,
            project_id=project_id,
            request_id=request_id,
            stage_run_id=run,
            attempt_id=attempt,
            task_id=None,
            kind="lessons",
            base_sha="a" * 40,
            head_sha=request.head_sha,
            snapshot_id="snapshot",
        )
        prepared = commit.prepare_outputs(store, scope, REGISTRY.stages[LEARN], "feature", output)
        return SimpleNamespace(lease=lease, prepared=prepared, at=at, run=run, request=request_id)

    def accept(case, repository=None, conn=None):
        if conn is None:
            with engine.begin() as own:
                return accept(case, repository, own)
        return commit.accept(
            conn,
            case.lease,
            case.prepared,
            registry=REGISTRY,
            now=case.at,
            repository=repository,
        )

    def learn(project_id, items, repository=None, **over):
        case = running(project_id, merged(project_id, **over), items)
        accept(case, repository)
        return case

    def versions(project_id):
        with engine.connect() as conn:
            return conn.execute(
                select(
                    t.knowledge_version,
                    t.knowledge_source.c.kind,
                    t.knowledge_source.c.stacks,
                )
                .join(t.knowledge_source, t.knowledge_source.c.id == t.knowledge_version.c.source_id)
                .where(t.knowledge_source.c.project_id == project_id)
                .order_by(t.knowledge_version.c.title)
            ).all()

    def origins(project_id):
        with engine.connect() as conn:
            return conn.execute(
                select(t.knowledge_origin).where(t.knowledge_origin.c.project_id == project_id)
            ).all()

    def events(project_id):
        with engine.connect() as conn:
            return [
                row.payload
                for row in conn.execute(
                    select(t.event.c.payload)
                    .where(
                        t.event.c.project_id == project_id,
                        t.event.c.type == "knowledge.lessons_proposed",
                    )
                    .order_by(t.event.c.stream_seq)
                )
            ]

    def status(case):
        with engine.connect() as conn:
            return conn.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == case.run))

    return SimpleNamespace(
        engine=engine,
        owner=owner,
        root=tmp_path,
        project=project,
        merged=merged,
        running=running,
        accept=accept,
        learn=learn,
        versions=versions,
        origins=origins,
        events=events,
        status=status,
        bind=bind_repository,
    )
