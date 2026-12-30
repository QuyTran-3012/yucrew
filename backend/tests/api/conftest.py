import functools
import os
import secrets
import socket
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, func, insert, select, text
from sqlalchemy.engine import make_url

from aegisflow.admin import owner as owner_admin
from aegisflow.api import app as app_module
from aegisflow.api import sessions
from aegisflow.orchestration.registry import load_registry
from aegisflow.settings import Settings

TEST_DATABASE = "aegisflow_test"
_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_URL = f"postgresql+psycopg://aegisflow@127.0.0.1:5436/{TEST_DATABASE}"


def _require_test_url(url: str) -> str:
    parsed = make_url(url)
    # libpq lấy dbname/service trong query thay cho tên database ở đường dẫn.
    if parsed.database != TEST_DATABASE or {"dbname", "service"} & parsed.query.keys():
        raise ValueError(f"tests only run against the {TEST_DATABASE} database")
    return url


def _describe_failure(url: str, error: Exception) -> str:
    """Chỉ nói "not reachable" khi không mở được TCP; luôn kèm lỗi gốc, không kèm mật khẩu."""
    parsed = make_url(url)
    reason = str(getattr(error, "orig", None) or error)
    if parsed.password:
        reason = reason.replace(str(parsed.password), "***")
    try:
        socket.create_connection((parsed.host or "localhost", parsed.port or 5432), timeout=5).close()
    except OSError:
        return f"test database is not reachable; run: scripts/test-db.sh up\n{reason}"
    return f"test database setup failed: {reason}"


@pytest.fixture
def require_test_url() -> Callable[[str], str]:
    return _require_test_url


@pytest.fixture
def describe_failure() -> Callable[[str, Exception], str]:
    return _describe_failure


_cached_registry = functools.cache(load_registry)


@pytest.fixture(autouse=True)
def cheap_setup(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Argon2 rẻ và registry chỉ đọc một lần. Test đánh dấu production_argon2 giữ tham số thật."""
    monkeypatch.setattr(app_module, "load_registry", _cached_registry)
    if request.node.get_closest_marker("production_argon2"):
        return
    cheap = functools.partial(PasswordHasher, time_cost=1, memory_cost=8, parallelism=1)
    monkeypatch.setattr(sessions, "PasswordHasher", cheap)
    monkeypatch.setattr(owner_admin, "PasswordHasher", cheap)


@pytest.fixture(scope="session")
def database_url() -> str:
    return _require_test_url(os.environ.get("YUCREW_TEST_DATABASE_URL", DEFAULT_URL))


@pytest.fixture(scope="session")
def engine(database_url: str) -> Iterator[Engine]:
    from aegisflow.db.engine import make_engine
    from aegisflow.db.migrate import migrate

    engine = make_engine(database_url)
    try:
        with engine.begin() as connection:
            assert connection.scalar(select(func.current_database())) == TEST_DATABASE
            connection.execute(text("DROP SCHEMA public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
            migrate(connection)
    except Exception as error:
        # pytrace=False: traceback đầy đủ sẽ in cả URL có mật khẩu.
        pytest.fail(_describe_failure(database_url, error), pytrace=False)
    yield engine
    engine.dispose()


@pytest.fixture
def db(engine: Engine) -> Iterator[Connection]:
    from aegisflow.db.tables import metadata

    # Chỉ TRUNCATE bảng đang có hàng: TRUNCATE mọi bảng trước mỗi test tốn hơn nhiều.
    probe = " UNION ALL ".join(
        f"SELECT '{name}' WHERE EXISTS (SELECT FROM \"{name}\")"
        for name in (
            *metadata.tables,
            "procrastinate_jobs",
            "procrastinate_workers",
            "procrastinate_events",
            "procrastinate_periodic_defers",
        )
    )
    with engine.begin() as connection:
        filled = connection.scalars(text(probe)).all()
        if filled:
            tables = ", ".join(f'"{name}"' for name in filled)
            connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    with engine.connect() as connection:
        yield connection


@pytest.fixture
def make_project(engine: Engine, db: Connection) -> Callable[[str], str]:
    from aegisflow.db import tables

    def make(name: str) -> str:
        project_id = uuid.uuid4().hex
        with engine.begin() as connection:
            connection.execute(insert(tables.project).values(id=project_id, name=name))
            connection.execute(insert(tables.stream_counter).values(project_id=project_id))
        return project_id

    return make


@pytest.fixture
def make_request(engine: Engine, db: Connection) -> Callable[..., str]:
    from aegisflow.db import tables

    def make(project_id: str, **over: object) -> str:
        request = tables.request
        with engine.begin() as connection:
            number = connection.scalar(
                select(func.count()).select_from(request).where(request.c.project_id == project_id)
            )
            values = {
                "project_id": project_id,
                "id": uuid.uuid4().hex,
                "key": f"REQ-{(number or 0) + 1:03d}",
                "title": "Request",
                "workflow": "feature",
                "status": "planning",
            } | over
            connection.execute(insert(request).values(**values))
        return str(values["id"])

    return make


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def password() -> str:
    return secrets.token_urlsafe(18)


@pytest.fixture
def owner(engine: Engine, db: Connection, password: str) -> str:
    """Chủ sở hữu có mật khẩu `password`; trả actor id."""
    from aegisflow.api import sessions
    from aegisflow.db import tables

    hasher = sessions.PasswordHasher()  # rẻ hay đúng tham số thật, theo fixture argon2_cost
    actor_id = uuid.uuid4().hex
    with engine.begin() as connection:
        connection.execute(insert(tables.actor).values(id=actor_id, kind="owner", name="owner"))
        connection.execute(
            insert(tables.owner_credential).values(
                actor_id=actor_id,
                password_hash=hasher.hash(password),
                recovery_hash=hasher.hash(secrets.token_urlsafe(32)),
            )
        )
    return actor_id


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(database_url=database_url, data_dir=tmp_path)


@pytest.fixture
def app(settings: Settings, engine: Engine, db: Connection, clock: FakeClock) -> FastAPI:
    from aegisflow.api.app import create_app

    return create_app(settings, engine, clock=clock)


@pytest.fixture
def client(app: FastAPI, settings: Settings) -> Iterator[TestClient]:
    with TestClient(app, base_url=settings.console_origin) as client:
        # Worker dựng tay trong test không khai phiên bản, nên API ở đây cũng không ghim.
        # Test về phiên bản tự đặt lại `app.state.agent_bundle`.
        app.state.agent_bundle = None
        yield client


@pytest.fixture
def signed_in(client: TestClient, owner: str, password: str, settings: Settings) -> dict[str, str]:
    """Đăng nhập chủ sở hữu trên `client`; trả header của một lệnh ghi."""
    origin = settings.console_origin
    response = client.post("/api/v1/session", json={"password": password}, headers={"Origin": origin})
    return {"Origin": origin, "X-CSRF-Token": response.json()["csrfToken"]}


@pytest.fixture
def member_project(engine: Engine, owner: str, make_project: Callable[[str], str]) -> Callable[[str], str]:
    """Project mà chủ sở hữu là thành viên."""
    from aegisflow.db import tables

    def make(name: str) -> str:
        project_id = make_project(name)
        with engine.begin() as connection:
            connection.execute(insert(tables.project_member).values(project_id=project_id, actor_id=owner))
        return project_id

    return make


@pytest.fixture
def bind_repository(engine: Engine, db: Connection) -> Callable[..., str]:
    """Gắn repository đã clone và đọc được vào project; `over` đổi từng cột."""
    from aegisflow.db import tables

    def bind(project_id: str, **over: object) -> str:
        repository_id = uuid.uuid4().hex
        values = {
            "project_id": project_id,
            "id": repository_id,
            "url": "https://github.com/example/repo",
            "identity": repository_id,
            "default_branch": "main",
            "profile_ref": repository_id,
            "permissions": {"can_read": True, "can_push": True, "can_open_pr": True},
            "permission_revision": 1,
            "epoch": 0,
            "revision": 1,
            "status": "ready",
            "clone_path": "clones/repo",
        } | over
        with engine.begin() as connection:
            connection.execute(
                insert(tables.repository_profile).values(project_id=project_id, ref=repository_id)
            )
            connection.execute(insert(tables.repository_binding).values(**values))
        return repository_id

    return bind


def gate_stage(workflow: str, kind: str) -> str:
    """Stage cổng của một loại, lấy từ registry để test không viết tay stage ID."""
    registry = _cached_registry(_ROOT)
    definition = registry.workflows[workflow]
    group = {"plan": definition.planning, "design": definition.design.stages, "pr": definition.final.stages}
    return next(stage for stage in group[kind] if registry.stages[stage].kind == "gate")


@dataclass(frozen=True)
class SeededGate:
    project_id: str
    request_id: str
    gate_run_id: str
    kind: str
    digest: str
    task_ids: dict[str, str]


@pytest.fixture
def add_gate(engine: Engine, db: Connection) -> Callable[..., SeededGate]:
    """Mở một cổng đang chờ cho request đã có, giống openGate của fixture web."""
    from aegisflow.db import tables

    def add(
        project_id: str,
        request_id: str,
        kind: str,
        workflow: str,
        *,
        digest: str | None = None,
        blockers: tuple[str, ...] = (),
        status: str = "waiting_approval",
        task_ids: dict[str, str] | None = None,
    ) -> SeededGate:
        gate_run_id = uuid.uuid4().hex
        digest = digest or secrets.token_hex(32)
        with engine.begin() as connection:
            from aegisflow.orchestration.cli_scope import enabled_clis, gate_scope

            latest = connection.execute(
                select(tables.plan)
                .where(tables.plan.c.project_id == project_id, tables.plan.c.request_id == request_id)
                .order_by(tables.plan.c.version.desc())
                .limit(1)
            ).first()
            scope = (
                gate_scope(connection, _cached_registry(_ROOT), latest, enabled_clis(connection))
                if kind == "plan" and latest is not None
                else {}
            )
            connection.execute(
                insert(tables.stage_run).values(
                    project_id=project_id,
                    id=gate_run_id,
                    request_id=request_id,
                    stage_id=gate_stage(workflow, kind),
                    scope="request",
                    revision=1,
                    status=status,
                )
            )
            connection.execute(
                insert(tables.gate).values(
                    project_id=project_id,
                    gate_run_id=gate_run_id,
                    request_id=request_id,
                    kind=kind,
                    target_revision=1,
                    revision=1,
                    digest=digest,
                    blockers=list(blockers),
                    **scope,
                )
            )
        return SeededGate(project_id, request_id, gate_run_id, kind, digest, task_ids or {})

    return add


@pytest.fixture
def seed_gate(
    engine: Engine, make_request: Callable[..., str], add_gate: Callable[..., SeededGate]
) -> Callable[..., SeededGate]:
    """Request có plan, task và một cổng đang chờ. `tasks` là {key: depends_on} theo thứ tự trong plan."""
    from aegisflow.db import tables

    def seed(
        project_id: str,
        kind: str = "plan",
        *,
        workflow: str = "small-change",
        tasks: dict[str, list[str]] | None = None,
        blockers: tuple[str, ...] = (),
        **over: object,
    ) -> SeededGate:
        tasks = {"TASK-1": []} if tasks is None else tasks
        status = "pr_open" if kind == "pr" else "waiting_approval"
        request_id = make_request(project_id, **{"workflow": workflow, "status": status} | over)
        digest = secrets.token_hex(32)
        artifact_stage, attempt_id, artifact_id = (uuid.uuid4().hex for _ in range(3))
        task_ids = {key: f"{request_id}-{key}" for key in tasks}
        payload = {"tasks": [{"key": key, "depends_on": deps} for key, deps in tasks.items()]}
        with engine.begin() as connection:
            connection.execute(
                insert(tables.stage_run).values(
                    project_id=project_id,
                    id=artifact_stage,
                    request_id=request_id,
                    stage_id=_cached_registry(_ROOT).workflows[workflow].planning[0],
                    scope="request",
                    revision=1,
                    status="succeeded",
                )
            )
            connection.execute(
                insert(tables.attempt).values(
                    project_id=project_id,
                    id=attempt_id,
                    stage_run_id=artifact_stage,
                    request_id=request_id,
                    generation=1,
                    policy_epoch=1,
                    ended_at=func.now(),
                )
            )
            connection.execute(
                insert(tables.artifact).values(
                    artifact_row(project_id, request_id, artifact_stage, attempt_id, "plan", id=artifact_id)
                )
            )
            connection.execute(
                insert(tables.plan).values(
                    project_id=project_id,
                    request_id=request_id,
                    version=1,
                    digest=digest,
                    payload=payload,
                    artifact_id=artifact_id,
                )
            )
            for key, task_id in task_ids.items():
                connection.execute(
                    insert(tables.task).values(
                        project_id=project_id,
                        id=task_id,
                        request_id=request_id,
                        key=key,
                        title=key,
                        status="planned",
                        revision=1,
                        token_estimate=1000,
                    )
                )
        return add_gate(
            project_id,
            request_id,
            kind,
            workflow,
            digest=digest if kind == "plan" else None,
            blockers=blockers,
            task_ids=task_ids,
        )

    return seed


def artifact_row(
    project_id: str,
    request_id: str,
    stage_run_id: str,
    attempt_id: str,
    kind: str,
    **over: object,
) -> dict[str, object]:
    return {
        "project_id": project_id,
        "id": uuid.uuid4().hex,
        "request_id": request_id,
        "stage_run_id": stage_run_id,
        "attempt_id": attempt_id,
        "kind": kind,
        "schema_version": 1,
        "scope": "request",
        "base_sha": "a" * 40,
        "snapshot_id": "snapshot",
        "sha256": secrets.token_hex(32),
        "blob_sha256": secrets.token_hex(32),
        "size_bytes": 1,
        "media_type": "application/json",
        "producer": "worker",
    } | over


@pytest.fixture
def add_artifact(engine: Engine, db: Connection) -> Callable[..., str]:
    """Thêm artifact cho request của một cổng đã seed, dùng lại stage run và attempt của plan."""
    from aegisflow.db import tables

    def add(seeded: SeededGate, kind: str, content: object, **over: object) -> str:
        artifact = tables.artifact
        with engine.begin() as connection:
            source = connection.execute(
                select(artifact.c.stage_run_id, artifact.c.attempt_id).where(
                    artifact.c.request_id == seeded.request_id, artifact.c.kind == "plan"
                )
            ).one()
            row = artifact_row(
                seeded.project_id,
                seeded.request_id,
                source.stage_run_id,
                str(over.pop("attempt_id", source.attempt_id)),
                kind,
                content=content,
                **over,
            )
            connection.execute(insert(artifact).values(row))
        return str(row["id"])

    return add
