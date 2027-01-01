"""Cài đặt có hiệu lực tại thời điểm đọc."""

from typing import Literal

from pydantic import Field
from sqlalchemy import Connection, func, select

from aegisflow.db import tables as t
from aegisflow.settings import Settings


def for_request(request) -> "EffectiveSettings":
    """Resolve owner-controlled settings against the latest committed database rows."""
    with request.app.state.engine.connect() as conn:
        return effective(conn, request.app.state.settings)


class EffectiveSettings(Settings):
    run_settings_invalid: bool = Field(default=False, exclude=True)
    knowledge_override: Literal["on", "off"] | None = Field(default=None, exclude=True)
    certified_knowledge: Literal["on", "off"] = Field(default="off", exclude=True)


def certified_settings(settings: Settings) -> Settings:
    if isinstance(settings, EffectiveSettings):
        return settings.model_copy(update={"knowledge": settings.certified_knowledge})
    return settings


def knowledge_for(settings: Settings, certified: str) -> Literal["on", "off"]:
    override = settings.knowledge_override if isinstance(settings, EffectiveSettings) else settings.knowledge
    return "on" if certified == "on" and override != "off" else "off"


def effective(conn: Connection, settings: Settings) -> EffectiveSettings:
    values = {}
    values.update(
        {row.key: row.value for row in conn.execute(select(t.safe_setting.c.key, t.safe_setting.c.value))}
    )
    run = {key: values.get(key, getattr(settings, key)) for key in RUN_KEYS}
    if any(key in values for key in RUN_KEYS) and (
        any(type(run[key]) is not str or run[key] not in RUN_VALUES[key] for key in RUN_KEYS)
        or run_contradictions(run)
    ):
        values.update(
            execution="simulated", github="simulated", merge="off", bootstrap="off", dependencies="off"
        )
        values["run_settings_invalid"] = True
    values["knowledge_override"] = values.get("knowledge")
    values["certified_knowledge"] = certified_settings(settings).knowledge
    if settings.preview_install_id is None:
        values["previews"] = "off"
    return EffectiveSettings.model_construct(**(settings.model_dump() | values))


def active_knowledge(conn: Connection, settings: Settings, installed) -> str:
    from pydantic import ValidationError

    from aegisflow.context.agent_bundle import Bundle, content_digest
    from aegisflow.evaluation.pointer import active_version

    version = active_version(conn)
    if version is None:
        return getattr(installed, "knowledge", settings.knowledge)
    row = conn.execute(select(t.agent_snapshot).where(t.agent_snapshot.c.version == version)).first()
    if row is None:
        return "off"
    try:
        bundle = Bundle.model_validate(row.content)
        if (
            content_digest(row.content) != row.content_digest
            or bundle.version != version
            or bundle.subject.model_dump(mode="json") != row.subject
        ):
            return "off"
        return bundle.knowledge
    except (ValidationError, ValueError, TypeError):
        return "off"


RUN_KEYS = ("execution", "github", "dependencies", "bootstrap", "merge")
RUN_VALUES = {
    "execution": ("simulated", "claude"),
    "github": ("simulated", "real"),
    "dependencies": ("off", "on"),
    "bootstrap": ("off", "on"),
    "merge": ("off", "on"),
}


def run_revision(conn: Connection) -> int:
    """Revision chung, giữ được cả sau khi trả một khóa về mặc định."""
    from sqlalchemy import BigInteger, cast, func

    audit = conn.scalar(
        select(func.max(cast(t.audit_log.c.detail["revision"].astext, BigInteger))).where(
            t.audit_log.c.action == "settings.changed",
            t.audit_log.c.detail["key"].astext.in_(RUN_KEYS),
        )
    )
    stored = conn.scalar(
        select(func.max(t.safe_setting.c.revision)).where(t.safe_setting.c.key.in_(RUN_KEYS))
    )
    return max(audit or 0, stored or 0)


def mark_applied(conn: Connection, service: str, revision: int) -> None:
    """Ghi biên nhận sau khi dịch vụ đã áp dụng; biên nhận cũ không lùi revision."""
    from sqlalchemy import func
    from sqlalchemy.dialects.postgresql import insert

    if service not in ("api", "worker", "preview") or type(revision) is not int or revision < 0:
        raise ValueError("invalid_settings_receipt")
    if revision > run_revision(conn):
        raise ValueError("settings_revision_unknown")
    stmt = insert(t.settings_applied).values(
        service=service, revision=revision, applied_at=func.clock_timestamp()
    )
    conn.execute(
        stmt.on_conflict_do_update(
            index_elements=[t.settings_applied.c.service],
            set_={"revision": stmt.excluded.revision, "applied_at": stmt.excluded.applied_at},
            where=t.settings_applied.c.revision <= stmt.excluded.revision,
        )
    )


def run_values(conn: Connection, settings: Settings) -> dict[str, str]:
    values = {key: getattr(settings, key) for key in RUN_KEYS}
    values.update(
        {
            row.key: row.value
            for row in conn.execute(
                select(t.safe_setting.c.key, t.safe_setting.c.value).where(t.safe_setting.c.key.in_(RUN_KEYS))
            )
        }
    )
    return values


def run_contradictions(values: dict[str, str]) -> tuple[str, ...]:
    reasons = []
    for key in ("merge", "bootstrap"):
        if values[key] == "on" and values["github"] != "real":
            reasons.append(f"{key}_requires_real_github")
    return tuple(reasons)


def _certified_profile(row) -> bool:
    from aegisflow.admin.owner import OwnerError
    from aegisflow.admin.runtime import validate_report

    if row.status != "enabled" or row.enabled_at is None or row.certified_at is None:
        return False
    report = row.report
    if not isinstance(report, dict) or row.report_digest != report.get("digest"):
        return False
    try:
        validate_report(report)
    except (OwnerError, ValueError, TypeError):
        return False
    profile = report.get("profile")
    return isinstance(profile, dict) and profile == profile | {
        "id": row.id,
        "cli": row.cli,
        "version": row.cli_version,
        "os": row.os,
        "backend": row.backend,
        "binary_sha256": row.binary_sha256,
    }


def run_requirements(
    conn: Connection, settings: Settings, values: dict[str, str], *, lock: bool = False
) -> dict[str, tuple[tuple[str, bool], ...]]:
    """Chỉ đọc bằng chứng và metadata, không đọc nội dung credential hay gọi CLI."""
    profiles_query = (
        select(t.runtime_profile)
        .where(t.runtime_profile.c.id.in_(("claude-linux", "codex-linux")))
        .order_by(t.runtime_profile.c.id)
    )
    probes_query = (
        select(t.runtime_probe)
        .where(t.runtime_probe.c.profile_id.in_(("claude-linux", "codex-linux")))
        .order_by(t.runtime_probe.c.profile_id)
    )
    accounts_query = select(t.runtime_account).order_by(t.runtime_account.c.id)
    tokens_query = select(t.repository_profile).order_by(
        t.repository_profile.c.project_id, t.repository_profile.c.ref
    )
    if lock:
        profiles_query = profiles_query.with_for_update(read=True)
        probes_query = probes_query.with_for_update(read=True)
        accounts_query = accounts_query.with_for_update(read=True)
        tokens_query = tokens_query.with_for_update(read=True)
    probes = {row.profile_id: row for row in conn.execute(probes_query)}
    profiles = tuple(
        row
        for row in conn.execute(profiles_query)
        if row.id == f"{row.cli}-linux"
        and row.cli in ("claude", "codex")
        and _certified_profile(row)
        and (
            row.id not in probes
            or (
                probes[row.id].path_found
                and probes[row.id].reason is None
                and probes[row.id].sha256 == row.binary_sha256
                and probes[row.id].version == row.cli_version
            )
        )
    )
    providers = {"anthropic" if row.cli == "claude" else "openai" for row in profiles}
    now = conn.scalar(select(func.clock_timestamp()))
    accounts = tuple(conn.execute(accounts_query))
    changing = set(
        conn.scalars(
            select(t.runtime_account_save_intent.c.target_account_id).where(
                t.runtime_account_save_intent.c.state.in_(("intended", "file_written"))
            )
        )
    )
    usable = any(
        row.provider in providers
        and row.status == "active"
        and row.enabled
        and row.revoked_at is None
        and row.needs_signin_at is None
        and row.id not in changing
        and (row.rate_limited_until is None or row.rate_limited_until <= now)
        and row.quota_exhausted_at is None
        for row in accounts
    )
    # Khi GitHub còn mô phỏng, worker chỉ lưu token với kết quả "simulated": đòi "checked" thì không bao giờ
    # bật được. Token bị từ chối không được lưu; worker kiểm thật token này sau khi chuyển.
    stored = any(
        row.token_stored and row.can_read and row.can_push and row.can_open_pr
        for row in conn.execute(tokens_query)
    )
    from aegisflow.delivery.merge_state import merge_disabled_reasons

    restore = "restore_not_rehearsed" not in merge_disabled_reasons(conn, settings)
    # Lệnh quản trị chỉ ghi biên nhận sau khi lưu thành công. API không có quyền đọc kho credential.
    creation = (
        conn.scalar(
            select(t.audit_log.c.action)
            .where(t.audit_log.c.action.in_(("github.bootstrap.token.set", "github.bootstrap.token.remove")))
            .order_by(t.audit_log.c.id.desc())
            .limit(1)
        )
        == "github.bootstrap.token.set"
    )
    return {
        "execution": (("cli_not_ready", bool(profiles)), ("account_not_usable", usable)),
        "github": (("repository_token_missing", stored),),
        "dependencies": (),
        "bootstrap": (
            ("bootstrap_requires_real_github", values["github"] == "real"),
            ("creation_token_missing", creation),
        ),
        "merge": (
            ("merge_requires_real_github", values["github"] == "real"),
            ("restore_not_rehearsed", restore),
        ),
    }
