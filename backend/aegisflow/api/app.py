"""Ứng dụng FastAPI. Không chạy migration và không phát /docs, /redoc, /openapi.json."""

import logging
import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from pydantic import Field
from sqlalchemy import Engine, select
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from starlette.responses import JSONResponse
from starlette.types import Scope

from aegisflow.api import (
    account_signin,
    accounts,
    agent_activation,
    agent_drafts,
    agent_registry,
    agent_suggestions,
    artifacts,
    ask_draft,
    ask_export,
    ask_manager,
    ask_metrics,
    ask_quick,
    ask_reports,
    ask_schedule,
    ask_stream,
    assignments,
    audit,
    bootstrap,
    bootstrap_intents,
    bootstrap_link,
    bootstrap_token,
    budget_commands,
    budget_policy,
    commands,
    conflicts,
    console,
    context_views,
    controls,
    decisions,
    delivery_views,
    design_threads,
    diagnostics,
    evaluation_office,
    evaluation_release,
    evaluation_versions,
    evaluations,
    first_run,
    fleet,
    follow_ups,
    guardrails,
    image_routes,
    knowledge,
    knowledge_commands,
    library,
    library_commands,
    library_outside,
    lists,
    pause_all,
    portfolio,
    previews,
    projects,
    quality_views,
    repositories,
    request_dependencies,
    requests,
    runtime_views,
    settings_views,
    skill_searches,
    skills_view,
    stream,
    system,
    system_health,
    usage_calls,
    usage_views,
)
from aegisflow.api.errors import (
    ApiError,
    database_unavailable,
    error_response,
    register_error_handlers,
)
from aegisflow.api.event_hub import EventHub
from aegisflow.api.security import MAX_BODY_BYTES, Guard, require_actor, writer
from aegisflow.api.sessions import (
    COOKIE,
    IDLE_TIMEOUT,
    MAX_AGE,
    THROTTLE_WINDOW,
    Actor,
    Clock,
    SessionStore,
    csrf_token,
    password_required,
    utcnow,
)
from aegisflow.bootstrap.templates import TemplateError, load_templates
from aegisflow.context import agent_versions
from aegisflow.context.config import ConfigError, load_context_config
from aegisflow.contracts.base import Contract
from aegisflow.effective_settings import effective
from aegisflow.evaluation.release_state import installed_host
from aegisflow.evaluation.subject import installed_subject
from aegisflow.library import bundled as bundled_library
from aegisflow.manager import answer as manager_answer
from aegisflow.manager import views as manager_views
from aegisflow.orchestration.registry import load_registry
from aegisflow.settings import Settings

_REPOSITORY_ROOT = Path(__file__).resolve().parents[3]  # chứa workflows/
_COOKIE_FLAGS = {"path": "/", "secure": True, "httponly": True, "samesite": "lax"}


class LoginBody(Contract):
    password: str = Field(max_length=1024, repr=False)


class SessionView(Contract):
    actor: Actor
    csrfToken: str
    defaultLanguage: Literal["vi", "en"] | None = None  # cho người chưa tự chọn ngôn ngữ


router = APIRouter()


def _session_view(request: Request, actor: Actor, token: str) -> SessionView:
    with request.app.state.engine.connect() as conn:
        language = effective(conn, request.app.state.settings).language
    return SessionView(actor=actor, csrfToken=csrf_token(token), defaultLanguage=language)


@router.post("/api/v1/session", response_model=SessionView)
def login(body: LoginBody, request: Request, response: Response) -> SessionView | JSONResponse:
    started = request.app.state.sessions.clock()
    result = request.app.state.sessions.login(body.password, request.cookies.get(COOKIE))
    if isinstance(result, timedelta):
        error = ApiError(429, "login_throttled", "Too many failed attempts, try again later")
        return error_response(
            error, request.state.trace_id, {"Retry-After": str(max(1, math.ceil(result.total_seconds())))}
        )
    if result == "wrong":
        raise ApiError(401, "invalid_credentials", "Wrong password")
    token, actor = result
    remaining = request.app.state.sessions.max_age - (request.app.state.sessions.clock() - started)
    response.set_cookie(COOKIE, token, max_age=max(0, int(remaining.total_seconds())), **_COOKIE_FLAGS)
    return _session_view(request, actor, token)


_FORWARDED_HEADERS = (
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-forwarded-port",
    "x-real-ip",
    "forwarded",
    "cf-connecting-ip",
    "cf-ray",
    "true-client-ip",
)


class LocalSessionInfo(Contract):
    available: bool


def _local_request(request: Request) -> bool:
    host = urlsplit(request.app.state.settings.console_origin).hostname
    # Địa chỉ peer là proxy nội bộ, không chứng minh nguồn của request.
    return bool(
        host
        and (host == "localhost" or host.endswith(".localhost"))
        and request.headers.getlist("x-yucrew-path") == ["direct"]
        and not any(request.headers.getlist(name) for name in _FORWARDED_HEADERS)
    )


@router.get("/api/v1/session/local", response_model=LocalSessionInfo)
def local_session_info(request: Request) -> LocalSessionInfo:
    from aegisflow.db.tables import owner_credential

    available = False
    origins = request.headers.getlist("origin")
    if _local_request(request) and (not origins or origins == [request.app.state.settings.console_origin]):
        try:
            with request.app.state.engine.connect() as conn:
                available = (
                    not password_required(conn)
                    and conn.scalar(select(owner_credential.c.actor_id)) is not None
                )
        except SQLAlchemyError:
            pass
    return LocalSessionInfo(available=available)


@router.post("/api/v1/session/local", response_model=SessionView)
def local_session(request: Request, response: Response) -> SessionView:
    if not _local_request(request):
        raise ApiError(403, "password_required", "Password required")
    started = request.app.state.sessions.clock()
    try:
        result = request.app.state.sessions.local_login(request.cookies.get(COOKIE))
    except SQLAlchemyError:
        result = None
    if result is None:
        raise ApiError(403, "password_required", "Password required")
    token, actor, expires_at = result
    now = request.app.state.sessions.clock()
    request_remaining = request.app.state.sessions.max_age - (now - started)
    remaining = min(expires_at - now, request_remaining)
    response.set_cookie(COOKIE, token, max_age=max(0, int(remaining.total_seconds())), **_COOKIE_FLAGS)
    return _session_view(request, actor, token)


@router.get("/api/v1/session")
def current_session(request: Request, actor: Annotated[Actor, Depends(require_actor)]) -> SessionView:
    return _session_view(request, actor, request.state.token)


@router.delete("/api/v1/session", status_code=204, dependencies=[Depends(writer)])
def logout(request: Request, response: Response) -> None:
    request.app.state.sessions.logout(request.state.token)
    response.delete_cookie(COOKIE, **_COOKIE_FLAGS)


@router.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


class DatabaseGuard(Guard):
    """Đổi lỗi kết nối ở bước kiểm phiên trước khi Guard xử lý lỗi chung."""

    async def _admit(self, scope: Scope, state: dict) -> None:
        try:
            await super()._admit(scope, state)
        except (OperationalError, InterfaceError) as error:
            failure = database_unavailable(error)
            if failure is not None:
                raise failure from None
            raise


def create_app(
    settings: Settings,
    engine: Engine,
    *,
    clock: Clock = utcnow,
    idle_timeout: timedelta = IDLE_TIMEOUT,
    max_age: timedelta = MAX_AGE,
    throttle_window: timedelta = THROTTLE_WINDOW,
    max_body_bytes: int = MAX_BODY_BYTES,
    stream_poll_interval: float = 5,
    stream_session_interval: float = 15,
    stream_heartbeat_interval: float = 15,
) -> FastAPI:
    hub = EventHub(engine.url.render_as_string(hide_password=False))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        bundle = (
            agent_versions.installed_bundle(_REPOSITORY_ROOT, settings) if app.state.context_config else None
        )
        app.state.agent_bundle = bundle
        if bundle is not None:
            with engine.begin() as conn:
                agent_versions.save(conn, bundle, "installed", bundle.version)
        hub.start()
        try:
            yield
        finally:
            await hub.stop()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.agent_bundle = None
    app.state.event_hub = hub
    app.state.stream_poll_interval = stream_poll_interval
    app.state.stream_session_interval = stream_session_interval
    app.state.stream_heartbeat_interval = stream_heartbeat_interval
    sessions = SessionStore(
        engine,
        clock=clock,
        idle_timeout=idle_timeout,
        max_age=max_age,
        throttle_window=throttle_window,
    )
    app.state.settings, app.state.engine, app.state.sessions = settings, engine, sessions
    app.state.budget_policy = settings.budget_policy()
    app.state.registry = load_registry(_REPOSITORY_ROOT)
    try:
        app.state.templates = load_templates(_REPOSITORY_ROOT)
    except (TemplateError, OSError) as error:
        logging.getLogger(__name__).error(
            "templates_unavailable code=%s", error.code if isinstance(error, TemplateError) else "io_error"
        )
        app.state.templates = None
    try:
        app.state.context_config = load_context_config(
            _REPOSITORY_ROOT, app.state.registry, settings.parsed_skill_roots()
        )
    except (ConfigError, OSError):
        app.state.context_config = None
    config = app.state.context_config
    app.state.subject = (
        installed_subject(
            config,
            settings,
            _REPOSITORY_ROOT,
            library_policy=bundled_library.policy(_REPOSITORY_ROOT, settings),
        )
        if config
        else None
    )
    app.state.evals_root = _REPOSITORY_ROOT
    app.state.release_host = installed_host(_REPOSITORY_ROOT)
    register_error_handlers(app)

    @app.exception_handler(OperationalError)
    @app.exception_handler(InterfaceError)
    async def database_error(request: Request, error: Exception) -> JSONResponse:
        failure = database_unavailable(error)
        if failure is None:
            raise error
        return error_response(failure, request.state.trace_id)

    app.add_middleware(
        DatabaseGuard,
        console_origin=settings.console_origin,
        sessions=sessions,
        max_body_bytes=max_body_bytes,
    )
    for routes in (
        router,
        accounts.router,
        assignments.router,
        system.router,
        ask_draft.router,
        ask_manager.router,
        ask_quick.router,
        ask_stream.router,
        ask_export.router,
        ask_metrics.router,
        ask_reports.router,
        ask_schedule.router,
        account_signin.router,
        bootstrap.router,
        bootstrap_intents.router,
        bootstrap_link.router,
        bootstrap_token.router,
        commands.router,
        budget_commands.router,
        budget_policy.router,
        console.router,
        context_views.router,
        library_commands.router,
        library_outside.router,
        library.router,
        quality_views.router,
        delivery_views.router,
        pause_all.router,
        portfolio.router,
        projects.router,
        conflicts.router,
        lists.router,
        audit.router,
        guardrails.router,
        follow_ups.router,
        fleet.router,
        image_routes.router,
        knowledge.project_router,
        knowledge.shared_router,
        knowledge_commands.project_router,
        knowledge_commands.shared_router,
        previews.router,
        request_dependencies.router,
        requests.router,
        decisions.router,
        design_threads.router,
        evaluations.router,
        evaluation_release.router,
        evaluation_office.router,
        evaluation_versions.router,
        agent_activation.router,
        agent_drafts.router,
        agent_suggestions.router,
        agent_registry.router,
        controls.router,
        manager_answer.router,
        manager_views.router,
        artifacts.router,
        repositories.router,
        runtime_views.router,
        settings_views.router,
        skills_view.router,
        skill_searches.router,
        stream.router,
        system_health.router,
        diagnostics.router,
        first_run.router,
        usage_views.router,
        usage_calls.router,
    ):
        app.include_router(routes)
    return app
