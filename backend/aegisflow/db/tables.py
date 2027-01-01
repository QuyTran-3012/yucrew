"""Bảng SQLAlchemy Core. Schema thật do migration tạo; test so hai bên với nhau."""

from enum import StrEnum
from typing import get_args

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    PrimaryKeyConstraint,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from aegisflow.contracts.artifacts import BLOB_KINDS, SystemKind, SystemRecord
from aegisflow.contracts.entities import (
    Approval,
    ErrorKind,
    GateKind,
    RequestStatus,
    Scope,
    StageRunStatus,
    TaskStatus,
)
from aegisflow.contracts.repositories import OperationStatus, RepositoryAction, RepositoryStatus

metadata = MetaData(
    naming_convention={
        "pk": "pk_%(table_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        "fk": "fk_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
    }
)


def _text(name: str, *, nullable: bool = False, **kwargs) -> Column:
    return Column(name, Text, nullable=nullable, **kwargs)


def _int(name: str, *, nullable: bool = False, **kwargs) -> Column:
    return Column(name, Integer, nullable=nullable, **kwargs)


def _big(name: str, *, nullable: bool = False, **kwargs) -> Column:
    return Column(name, BigInteger, nullable=nullable, **kwargs)


def _count(name: str) -> Column:
    return _int(name, server_default=text("0"))


def _flag(name: str, default: str = "false") -> Column:
    return Column(name, Boolean, nullable=False, server_default=text(default))


def _time(name: str, *, nullable: bool = False, now: bool = False) -> Column:
    return Column(
        name, DateTime(timezone=True), nullable=nullable, server_default=func.now() if now else None
    )


def _json(name: str, *, nullable: bool = False) -> Column:
    return Column(name, JSONB(none_as_null=True), nullable=nullable)


def _texts(name: str) -> Column:
    return Column(name, ARRAY(Text), nullable=False, server_default=text("'{}'"))


def _identity(name: str, **kwargs) -> Column:
    return Column(name, BigInteger, Identity(always=True), nullable=False, **kwargs)


def _singleton() -> tuple[Column, CheckConstraint]:
    return (
        Column("singleton", Boolean, primary_key=True, server_default=text("true")),
        CheckConstraint("singleton", name="singleton"),
    )


def _one_of(column: str, values: type[StrEnum] | tuple[str, ...]) -> CheckConstraint:
    allowed = ", ".join(f"'{value}'" for value in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=column)


def _fk(table: str, *columns: str, to: tuple[str, ...] | None = None) -> ForeignKeyConstraint:
    targets = to or (*columns[:-1], "id")
    return ForeignKeyConstraint(columns, [f"{table}.{name}" for name in targets])


def _project_fk() -> ForeignKeyConstraint:
    return _fk("project", "project_id", to=("id",))


def _actor_fk() -> ForeignKeyConstraint:
    return _fk("actor", "actor_id", to=("id",))


def _request_fk() -> ForeignKeyConstraint:
    return _fk("request", "project_id", "request_id")


def _stage_run_fk(column: str) -> ForeignKeyConstraint:
    return _fk("stage_run", "project_id", "request_id", column)


actor = Table(
    "actor",
    metadata,
    _text("id", primary_key=True),
    _text("kind"),
    _text("name"),
    _time("created_at", now=True),
    _one_of("kind", ("owner", "manager", "worker")),
)

owner_credential = Table(
    "owner_credential",
    metadata,
    *_singleton(),
    _text("actor_id"),
    _text("password_hash"),
    _text("recovery_hash"),
    _time("updated_at", now=True),
    _actor_fk(),
    Index(None, "actor_id"),
)

session = Table(
    "session",
    metadata,
    _text("token_sha256", primary_key=True),
    _text("actor_id"),
    _time("created_at", now=True),
    _time("last_seen_at", now=True),
    _time("expires_at"),
    _time("revoked_at", nullable=True),
    _flag("passwordless"),
    _actor_fk(),
    Index(None, "actor_id"),
)

login_throttle = Table(
    "login_throttle",
    metadata,
    *_singleton(),
    _count("failures"),
    _time("blocked_until", nullable=True),
)

project = Table(
    "project",
    metadata,
    _text("id", primary_key=True),
    _text("name"),
    _int("config_version", server_default=text("1")),
    _time("created_at", now=True),
    # Tăng khi thu hồi tri thức vì quyền; bản đọc trước đó không dùng tiếp được.
    _count("knowledge_epoch"),
    CheckConstraint("knowledge_epoch >= 0", name="knowledge_epoch"),
)

project_member = Table(
    "project_member",
    metadata,
    _text("project_id"),
    _text("actor_id"),
    PrimaryKeyConstraint("project_id", "actor_id"),
    _project_fk(),
    _actor_fk(),
    Index(None, "actor_id"),
)

request = Table(
    "request",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("key"),
    _text("title"),
    _text("description", nullable=True),
    _text("workflow"),
    _flag("touches_ui"),
    _flag("touches_backend"),
    _flag("has_approved_baseline"),
    _text("design_choice", nullable=True),
    _json("current_state_ceiling", nullable=True),
    _json("outside_stack_choice", nullable=True),
    _text("design_scope", nullable=True),
    _json("intake_facts", nullable=True),
    _text("design_review_state", nullable=True),
    _text("design_review_repaired_digest", nullable=True),
    CheckConstraint("design_choice IN ('auto', 'always', 'skip')", name="design_choice"),
    CheckConstraint("design_scope IN ('none', 'delta', 'full')", name="design_scope"),
    CheckConstraint("jsonb_typeof(intake_facts) = 'object'", name="intake_facts"),
    CheckConstraint(
        "design_review_state IN ('pending', 'reviewed', 'unreviewed')", name="design_review_state"
    ),
    CheckConstraint(
        "design_review_repaired_digest IS NULL OR design_review_repaired_digest ~ '^[0-9a-f]{64}$'",
        name="design_review_repaired_digest",
    ),
    _flag("draft"),
    _text("status"),
    _text("previous_status", nullable=True),
    _text("blocked_reason", nullable=True),
    _int("revision", server_default=text("1")),
    _count("cursor"),
    _count("policy_epoch"),
    _count("extra_attempts"),
    # Chủ sở hữu nâng; NULL thì theo workflow.
    _int("budget_minutes", nullable=True),
    _text("current_stage_id", nullable=True),
    _text("base_sha", nullable=True),
    _time("base_fetched_at", nullable=True),
    _text("base_refresh_error", nullable=True),
    _text("head_sha", nullable=True),
    _text("design_feedback", nullable=True),
    _json("merge", nullable=True),
    _time("created_at", now=True),
    _time("updated_at", now=True),
    PrimaryKeyConstraint("project_id", "id"),
    UniqueConstraint("project_id", "key"),
    _project_fk(),
    _one_of("status", RequestStatus),
    _one_of("previous_status", RequestStatus),
    CheckConstraint("revision >= 1", name="revision"),
    CheckConstraint("policy_epoch >= 0 AND extra_attempts >= 0", name="orchestration_counts"),
    CheckConstraint("budget_minutes IS NULL OR budget_minutes > 0", name="budget_minutes"),
    CheckConstraint(
        "base_refresh_error IS NULL OR base_refresh_error IN ('network_failed','auth_failed','not_found',"
        "'credential_missing','transport_failed','remote_invalid','clone_invalid','git_failed','refresh_failed','read_required')",
        name="base_refresh_error",
    ),
    _text("route_rule_version", nullable=True),
    _json("route_rules", nullable=True),
    _text("agent_version", nullable=True),
    _json("library_binding", nullable=True),
    CheckConstraint("jsonb_typeof(library_binding) = 'object'", name="library_binding"),
    _fk("agent_snapshot", "agent_version", to=("version",)),
    Index(None, "agent_version"),
    CheckConstraint(
        (
            "(route_rule_version IS NULL) = (route_rules IS NULL) AND (route_rules IS "
            "NULL OR jsonb_typeof(route_rules) = 'object')"
        ),
        name="route_rule_pair",
    ),
    CheckConstraint(
        "route_rule_version IS NULL OR length(route_rule_version) > 0", name="route_rule_version"
    ),
)
Index("ix_request_keyset", request.c.project_id, request.c.created_at.desc(), request.c.id.desc())

request_dependency = Table(
    "request_dependency",
    metadata,
    _text("project_id"),
    _text("request_id"),
    _text("needs_request_id"),
    _text("condition", server_default=text("'merged'")),
    _text("actor_id"),
    _time("created_at", now=True),
    # Bằng chứng chỉ có hiệu lực cho đúng head đã kiểm tra ngoài khóa.
    _text("proven_base_sha", nullable=True),
    PrimaryKeyConstraint("project_id", "request_id", "needs_request_id"),
    _request_fk(),
    _fk("request", "project_id", "needs_request_id"),
    _actor_fk(),
    CheckConstraint("request_id <> needs_request_id", name="not_self"),
    CheckConstraint("condition = 'merged'", name="condition"),
    Index(None, "project_id", "needs_request_id"),
    Index(None, "actor_id"),
)

task = Table(
    "task",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _text("key"),
    _text("title"),
    _text("status"),
    _int("revision"),
    _big("token_estimate"),
    _text("retry_kind", server_default=text("'temporary'")),
    _count("retry_temporary"),
    _count("retry_fix"),
    _count("retry_scope"),
    _flag("reconciled", "true"),
    _big("reserved_tokens", nullable=True),
    _big("pending_tokens", nullable=True),
    PrimaryKeyConstraint("project_id", "id"),
    UniqueConstraint("project_id", "request_id", "key"),
    UniqueConstraint("project_id", "request_id", "id"),
    _request_fk(),
    _one_of("status", TaskStatus),
    _one_of("retry_kind", ("temporary", "fix", "scope")),
    CheckConstraint("revision >= 1", name="revision"),
)

plan = Table(
    "plan",
    metadata,
    _text("project_id"),
    _text("request_id"),
    _int("version"),
    _text("digest"),
    _json("payload"),
    _json("derived_from", nullable=True),
    _text("artifact_id"),
    _time("created_at", now=True),
    PrimaryKeyConstraint("project_id", "request_id", "version"),
    _request_fk(),
    _fk("artifact", "project_id", "request_id", "artifact_id"),
    Index(None, "project_id", "request_id", "artifact_id"),
    CheckConstraint("version >= 1", name="version"),
)

design_revision = Table(
    "design_revision",
    metadata,
    _text("project_id"),
    _text("request_id"),
    _int("revision"),
    _text("digest"),
    _texts("artifact_ids"),
    _text("feedback", nullable=True),
    _time("created_at", now=True),
    PrimaryKeyConstraint("project_id", "request_id", "revision"),
    _request_fk(),
    CheckConstraint("revision >= 1", name="revision"),
)

design_thread = Table(
    "design_thread",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _text("target_kind"),
    _text("target_id"),
    _text("opened_digest"),
    _text("body"),
    _text("created_by"),
    _time("created_at", now=True),
    _text("status"),
    _text("closed_by", nullable=True),
    _time("closed_at", nullable=True),
    _text("close_reason", nullable=True),
    _int("revision", server_default=text("1")),
    PrimaryKeyConstraint("project_id", "id"),
    _request_fk(),
    _fk("actor", "created_by", to=("id",)),
    _fk("actor", "closed_by", to=("id",)),
    _one_of("target_kind", ("component", "token", "screen", "node")),
    _one_of("status", ("open", "closed")),
    CheckConstraint("length(target_id) BETWEEN 1 AND 2000", name="target_id"),
    CheckConstraint("length(body) BETWEEN 1 AND 4000", name="body"),
    CheckConstraint("revision >= 1", name="revision"),
    CheckConstraint(
        "(status = 'closed') = (closed_by IS NOT NULL AND closed_at IS NOT NULL "
        "AND close_reason IS NOT NULL)",
        name="closed_fields",
    ),
    Index(None, "project_id", "request_id", "status"),
    Index(None, "created_by"),
    Index(None, "closed_by"),
)

stage_run = Table(
    "stage_run",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _text("task_id", nullable=True),
    _text("stage_id"),
    _int("step_index", nullable=True),
    _int("run_no", server_default=text("1")),
    _int("plan_version", nullable=True),
    _text("reason", nullable=True),
    _time("queued_at", now=True),
    _time("not_before", nullable=True),
    _text("scope"),
    _int("revision"),
    _text("status"),
    _identity("seq"),
    PrimaryKeyConstraint("project_id", "id"),
    UniqueConstraint("project_id", "request_id", "id"),
    _request_fk(),
    _fk("task", "project_id", "request_id", "task_id"),
    Index(None, "project_id", "request_id", "task_id"),
    _one_of("scope", Scope),
    _one_of("status", StageRunStatus),
    CheckConstraint("(scope = 'task') = (task_id IS NOT NULL)", name="scope_task"),
    CheckConstraint("status <> 'skipped' OR reason IS NOT NULL", name="skipped_reason"),
    CheckConstraint("revision >= 1", name="revision"),
    Index(
        "ix_stage_run_quota_due",
        "not_before",
        "queued_at",
        "project_id",
        "id",
        postgresql_where=text("reason = 'quota' AND status = 'queued'"),
    ),
)
Index(
    "uq_stage_run_step",
    stage_run.c.project_id,
    stage_run.c.request_id,
    stage_run.c.step_index,
    stage_run.c.run_no,
    unique=True,
    postgresql_where=stage_run.c.step_index.is_not(None),
)

gate = Table(
    "gate",
    metadata,
    _text("project_id"),
    _text("gate_run_id"),
    _text("request_id"),
    _text("kind"),
    _int("target_revision"),
    _int("revision"),
    _text("digest"),
    _json("design_bundle", nullable=True),
    _texts("blockers"),
    _time("opened_at", now=True),
    _time("closed_at", nullable=True),
    _text("closed_reason", nullable=True),
    PrimaryKeyConstraint("project_id", "gate_run_id"),
    # Đích cho khóa ngoại của approval: quyết định phải đúng loại cổng.
    UniqueConstraint("project_id", "gate_run_id", "kind"),
    _stage_run_fk("gate_run_id"),
    Index(None, "project_id", "request_id", "gate_run_id"),
    _one_of("kind", GateKind),
    _one_of("closed_reason", ("request_cancelled", "pr_closed", "superseded")),
    CheckConstraint("revision >= 1 AND target_revision >= 1", name="revision"),
    Column("enabled_clis", ARRAY(Text), nullable=True),
    _text("scope_digest", nullable=True),
    _text("config_version", nullable=True),
    _int("scope_plan_version", nullable=True),
    CheckConstraint(
        ("num_nonnulls(enabled_clis,scope_digest,config_version,scope_plan_version) IN (0,4)"),
        name="cli_scope_pair",
    ),
    CheckConstraint(
        (
            "enabled_clis <@ ARRAY['claude','codex']::text[] AND "
            "array_position(enabled_clis,NULL) IS NULL AND cardinality(enabled_clis) <= 2"
            " AND (cardinality(enabled_clis) < 2 OR enabled_clis[1] <> enabled_clis[2])"
        ),
        name="enabled_clis",
    ),
    CheckConstraint(
        ("scope_digest ~ '^[0-9a-f]{64}$' AND length(config_version) > 0 AND scope_plan_version >= 1"),
        name="cli_scope",
    ),
)

approval = Table(
    "approval",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _text("gate_run_id"),
    _text("gate"),
    _text("target_id"),
    _int("revision"),
    _text("digest"),
    _json("design_bundle", nullable=True),
    _text("decision"),
    _text("actor_id"),
    _text("repo", nullable=True),
    _int("pr_number", nullable=True),
    _text("target_branch", nullable=True),
    _text("base_sha", nullable=True),
    _text("head_sha", nullable=True),
    _text("evidence_digest", nullable=True),
    _text("comment", nullable=True),
    _time("decided_at", now=True),
    _flag("active", "true"),
    PrimaryKeyConstraint("project_id", "id"),
    UniqueConstraint("project_id", "gate_run_id"),
    _stage_run_fk("gate_run_id"),
    _fk("gate", "project_id", "gate_run_id", "gate", to=("project_id", "gate_run_id", "kind")),
    _actor_fk(),
    Index(None, "project_id", "request_id", "gate_run_id"),
    Index(None, "project_id", "gate_run_id", "gate"),
    Index(None, "actor_id"),
    _one_of("gate", GateKind),
    _one_of("decision", get_args(Approval.model_fields["decision"].annotation)),
    CheckConstraint("revision >= 1", name="revision"),
    Column("enabled_clis", ARRAY(Text), nullable=True),
    _text("scope_digest", nullable=True),
    _text("config_version", nullable=True),
    _int("scope_plan_version", nullable=True),
    CheckConstraint(
        ("num_nonnulls(enabled_clis,scope_digest,config_version,scope_plan_version) IN (0,4)"),
        name="cli_scope_pair",
    ),
    CheckConstraint(
        (
            "enabled_clis <@ ARRAY['claude','codex']::text[] AND "
            "array_position(enabled_clis,NULL) IS NULL AND cardinality(enabled_clis) <= 2"
            " AND (cardinality(enabled_clis) < 2 OR enabled_clis[1] <> enabled_clis[2])"
        ),
        name="enabled_clis",
    ),
    CheckConstraint(
        ("scope_digest ~ '^[0-9a-f]{64}$' AND length(config_version) > 0 AND scope_plan_version >= 1"),
        name="cli_scope",
    ),
)

approval_carryover = Table(
    "approval_carryover",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("approval_id"),
    _int("revision", server_default=text("1")),
    _json("payload"),
    _identity("seq"),
    PrimaryKeyConstraint("project_id", "id"),
    _fk("approval", "project_id", "approval_id"),
    Index(None, "project_id", "approval_id"),
)

attempt = Table(
    "attempt",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("stage_run_id"),
    _text("request_id"),
    _text("worker_id", nullable=True),
    _time("heartbeat_at", nullable=True),
    _flag("holds_write"),
    _int("revision", server_default=text("1")),
    _int("generation"),
    _int("policy_epoch"),
    _time("lease_expires_at", nullable=True),
    _text("cli", nullable=True),
    _text("model", nullable=True),
    _text("error_kind", nullable=True),
    _time("started_at", now=True),
    _time("ended_at", nullable=True),
    _text("executor", server_default=text("'unknown'")),
    _text("outcome", nullable=True),
    _one_of("executor", ("real", "simulated", "machine", "unknown")),
    _one_of("outcome", ("passed", "failed", "cancelled", "quota")),
    CheckConstraint("outcome IS NULL OR ended_at IS NOT NULL", name="outcome_ended"),
    Index(
        "ix_attempt_project_ended",
        "project_id",
        "ended_at",
        "id",
        postgresql_where=text("ended_at IS NOT NULL"),
    ),
    _json("budget", nullable=True),
    _json("commands", nullable=True),
    _texts("input_artifact_ids"),
    _texts("output_artifact_ids"),
    _big("reserved_tokens", nullable=True),
    _big("pending_tokens", nullable=True),
    _text("checkpoint_id", nullable=True),
    _text("subject_version", nullable=True),
    PrimaryKeyConstraint("project_id", "id"),
    UniqueConstraint("project_id", "stage_run_id", "id"),
    UniqueConstraint("project_id", "stage_run_id", "generation"),
    _fk("stage_run", "project_id", "request_id", "stage_run_id"),
    Index(None, "project_id", "request_id", "stage_run_id"),
    _fk("system_record", "project_id", "checkpoint_id"),
    Index(None, "project_id", "checkpoint_id"),
    _one_of("error_kind", ErrorKind),
    CheckConstraint("subject_version ~ '^[0-9a-f]{64}$'", name="subject_version"),
    CheckConstraint("generation >= 0 AND policy_epoch >= 0", name="counters"),
    CheckConstraint(
        "NOT holds_write OR (lease_expires_at IS NOT NULL AND ended_at IS NULL)", name="writer_lease"
    ),
    _text("account_id", nullable=True),
    _int("account_epoch", nullable=True),
    _text("route_reason", nullable=True),
    _text("route_rule_version", nullable=True),
    _fk("runtime_account", "account_id"),
    Index(None, "account_id"),
    UniqueConstraint("project_id", "id", "generation"),
    CheckConstraint(
        (
            "num_nonnulls(account_id,account_epoch,route_reason,route_rule_version) = 0 "
            "OR (num_nonnulls(account_id,account_epoch,route_reason,route_rule_version) ="
            " 4 AND cli IN ('claude','codex') AND cli IS NOT NULL AND model IS NOT NULL "
            "AND account_epoch >= 1)"
        ),
        name="route_pair",
    ),
    UniqueConstraint("project_id", "request_id", "id"),
)
Index(
    "uq_attempt_writer",
    attempt.c.project_id,
    attempt.c.request_id,
    unique=True,
    postgresql_where=attempt.c.holds_write,
)

# ID quỹ: g:<khóa> hoặc p:<độ dài project_id>:<project_id>:<khóa>.
_fund_owner = "'p:' || length(project_id)::text || ':' || project_id || ':'"

budget_policy = Table(
    "budget_policy",
    metadata,
    _identity("id", primary_key=True),
    _text("project_id", nullable=True),
    _big("revision"),
    _big("day_tokens"),
    Column("alert_percent", Integer, nullable=False),
    _text("actor_id"),
    _text("reason"),
    _text("command_key", nullable=True),
    _time("created_at", now=True),
    _project_fk(),
    _actor_fk(),
    CheckConstraint("revision > 0", name="revision"),
    CheckConstraint("day_tokens > 0", name="day_tokens"),
    CheckConstraint("alert_percent BETWEEN 1 AND 100", name="alert_percent"),
    CheckConstraint("length(reason) BETWEEN 1 AND 500 AND reason ~ '[^[:space:]]'", name="reason"),
    UniqueConstraint("project_id", "revision", postgresql_nulls_not_distinct=True),
    Index(None, "actor_id"),
    Index(
        "uq_budget_policy_global_command",
        "actor_id",
        "command_key",
        unique=True,
        postgresql_where=text("project_id IS NULL AND command_key IS NOT NULL"),
    ),
)

budget_fund = Table(
    "budget_fund",
    metadata,
    _text("id", primary_key=True),
    _text("scope"),
    _text("project_id", nullable=True),
    _text("scope_key"),
    _text("period", nullable=True),
    _big("limit_tokens", nullable=True),
    _big("spent_tokens", server_default=text("0")),
    _big("held_tokens", server_default=text("0")),
    _time("alerted_at", nullable=True),
    _project_fk(),
    _one_of("scope", ("global_day", "project_day", "ask_day", "ask_question", "request", "task", "stage")),
    CheckConstraint(
        "(scope IN ('global_day', 'ask_day', 'ask_question')) = (project_id IS NULL)", name="project_scope"
    ),
    CheckConstraint(
        "(scope IN ('global_day', 'project_day', 'ask_day')) = (period IS NOT NULL)", name="period_scope"
    ),
    CheckConstraint("spent_tokens >= 0 AND held_tokens >= 0", name="counters"),
    CheckConstraint("limit_tokens IS NULL OR limit_tokens > 0", name="limit_tokens"),
    CheckConstraint(
        f"starts_with(id, CASE WHEN project_id IS NULL THEN 'g:' ELSE {_fund_owner} END)", name="owner"
    ),
    UniqueConstraint("scope", "project_id", "scope_key", "period", postgresql_nulls_not_distinct=True),
    Index(None, "project_id", "period"),
)

reservation = Table(
    "reservation",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id", nullable=True),
    _text("attempt_id", nullable=True),
    _text("parent_id", nullable=True),
    _text("status"),
    _big("reserved_tokens"),
    _big("spent_tokens", server_default=text("0")),
    _time("pending_since", nullable=True),
    _time("settled_at", nullable=True),
    _time("created_at", now=True),
    PrimaryKeyConstraint("project_id", "id"),
    _project_fk(),
    _request_fk(),
    _fk("attempt", "project_id", "attempt_id"),
    _fk("reservation", "project_id", "parent_id"),
    _one_of("status", ("held", "pending", "settled")),
    CheckConstraint("reserved_tokens > 0", name="reserved_tokens"),
    CheckConstraint("spent_tokens >= 0", name="spent_tokens"),
    CheckConstraint("status <> 'settled' OR settled_at IS NOT NULL", name="settled_at"),
    CheckConstraint("status <> 'pending' OR pending_since IS NOT NULL", name="pending_since"),
    Index(None, "project_id", "attempt_id"),
    Index(None, "project_id", "request_id"),
    Index(None, "project_id", "parent_id"),
    Index("ix_reservation_pending_since", "pending_since", postgresql_where=text("status = 'pending'")),
    Index(
        "uq_reservation_main_attempt",
        "project_id",
        "attempt_id",
        unique=True,
        postgresql_where=text("parent_id IS NULL"),
    ),
)

reservation_fund = Table(
    "reservation_fund",
    metadata,
    _text("project_id"),
    _text("reservation_id"),
    _text("fund_id"),
    _big("held_tokens", server_default=text("0")),
    _big("spent_tokens", server_default=text("0")),
    PrimaryKeyConstraint("project_id", "reservation_id", "fund_id"),
    _fk("reservation", "project_id", "reservation_id"),
    _fk("budget_fund", "fund_id"),
    CheckConstraint("held_tokens >= 0 AND spent_tokens >= 0", name="counters"),
    CheckConstraint(f"starts_with(fund_id, 'g:') OR starts_with(fund_id, {_fund_owner})", name="owner"),
    Index(None, "fund_id"),
)

tariff = Table(
    "tariff",
    metadata,
    _text("provider"),
    _text("model"),
    _text("revision"),
    _time("effective_from"),
    _text("currency"),
    _json("prices"),
    PrimaryKeyConstraint("provider", "model", "revision"),
    CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency"),
)

usage_record = Table(
    "usage_record",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("attempt_id"),
    _text("provider"),
    # NULL khi lời gọi chỉ có khóa phía adapter; NULL không đụng unique.
    _text("source_namespace", nullable=True),
    _text("provider_call_id", nullable=True),
    _text("reservation_id", nullable=True),
    _text("parent_id", nullable=True),
    _text("adapter_namespace", nullable=True),
    _text("adapter_call_key", nullable=True),
    _json("payload"),
    _identity("seq"),
    PrimaryKeyConstraint("project_id", "id"),
    UniqueConstraint("provider", "source_namespace", "provider_call_id"),
    _fk("attempt", "project_id", "attempt_id"),
    Index(None, "project_id", "attempt_id"),
    _fk("reservation", "project_id", "reservation_id"),
    _fk("usage_record", "project_id", "parent_id"),
    Index(None, "project_id", "reservation_id"),
    Index(None, "project_id", "parent_id"),
    Index(
        "uq_usage_record_adapter_call",
        "adapter_namespace",
        "adapter_call_key",
        unique=True,
        postgresql_where=text("adapter_namespace IS NOT NULL AND adapter_call_key IS NOT NULL"),
    ),
)

_blob_kinds = ", ".join(f"'{kind}'" for kind in sorted(BLOB_KINDS))
artifact = Table(
    "artifact",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _text("task_id", nullable=True),
    _text("stage_run_id"),
    _text("attempt_id"),
    _text("kind"),
    _int("schema_version"),
    _text("scope"),
    _text("base_sha"),
    _text("head_sha", nullable=True),
    _text("snapshot_id"),
    _text("sha256"),
    _int("revision", server_default=text("1")),
    _text("blob_sha256"),
    _big("size_bytes"),
    _text("media_type"),
    _json("content", nullable=True),
    _text("producer"),
    _time("created_at", now=True),
    _time("retain_until", nullable=True),
    PrimaryKeyConstraint("project_id", "id"),
    UniqueConstraint("project_id", "request_id", "id"),
    _request_fk(),
    _stage_run_fk("stage_run_id"),
    _fk("attempt", "project_id", "stage_run_id", "attempt_id"),
    _fk("task", "project_id", "request_id", "task_id"),
    Index(None, "project_id", "request_id", "stage_run_id"),
    Index(None, "project_id", "stage_run_id", "attempt_id"),
    Index(None, "project_id", "request_id", "task_id"),
    _one_of("scope", Scope),
    CheckConstraint("(scope = 'task') = (task_id IS NOT NULL)", name="scope_task"),
    CheckConstraint(f"content IS NULL OR kind NOT IN ({_blob_kinds})", name="content_kind"),
    CheckConstraint("size_bytes >= 0", name="size_bytes"),
)

system_record = Table(
    "system_record",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _text("kind"),
    _text("producer"),
    _json("payload"),
    PrimaryKeyConstraint("project_id", "id"),
    _request_fk(),
    Index(None, "project_id", "request_id"),
    _one_of("kind", get_args(SystemKind.__value__)),
    _one_of("producer", get_args(SystemRecord.model_fields["producer"].annotation)),
)

request_diff = Table(
    "request_diff",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _int("revision", server_default=text("1")),
    _text("head_sha"),
    _text("text"),
    _texts("files"),
    _time("created_at", now=True),
    PrimaryKeyConstraint("project_id", "id"),
    _request_fk(),
    Index(None, "project_id", "request_id"),
)

pr_check = Table(
    "pr_check",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _int("revision", server_default=text("1")),
    _text("head_sha"),
    _text("code"),
    Column("passed", Boolean, nullable=False),
    _time("created_at", now=True),
    PrimaryKeyConstraint("project_id", "id"),
    _request_fk(),
    Index(None, "project_id", "request_id"),
)

manager_decision = Table(
    "manager_decision",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _int("revision", server_default=text("1")),
    _text("code"),
    _time("at", now=True),
    _text("source", server_default=text("'policy'")),
    _text("cause"),
    _text("action"),
    _int("remaining_retries"),
    _text("stage_run_id", nullable=True),
    _text("rule", nullable=True),
    _json("before", nullable=True),
    _json("after", nullable=True),
    _text("event_key", nullable=True),
    _fk("stage_run", "project_id", "stage_run_id"),
    Index(None, "project_id", "stage_run_id"),
    Index(
        "uq_manager_decision_event",
        "project_id",
        "event_key",
        unique=True,
        postgresql_where=text("event_key IS NOT NULL"),
    ),
    PrimaryKeyConstraint("project_id", "id"),
    _request_fk(),
    Index(None, "project_id", "request_id"),
    _one_of("source", ("policy", "llm")),
    CheckConstraint("remaining_retries >= 0", name="remaining_retries"),
    _text("attempt_id", nullable=True),
    _fk("attempt", "project_id", "request_id", "attempt_id", to=("project_id", "request_id", "id")),
    Index(None, "project_id", "request_id", "attempt_id"),
)

stream_counter = Table(
    "stream_counter",
    metadata,
    _text("project_id", primary_key=True),
    _big("last_seq", server_default=text("0")),
    _project_fk(),
    CheckConstraint("last_seq >= 0", name="last_seq"),
)

event = Table(
    "event",
    metadata,
    _text("project_id"),
    _big("stream_seq"),
    _text("schema_version"),
    _text("type"),
    _json("payload"),
    _text("attempt_id", nullable=True),
    _int("generation", nullable=True),
    _int("policy_epoch", nullable=True),
    _text("actor_id", nullable=True),
    _time("created_at", now=True),
    PrimaryKeyConstraint("project_id", "stream_seq"),
    _project_fk(),
    _actor_fk(),
    Index(None, "actor_id"),
    CheckConstraint("stream_seq >= 1", name="stream_seq"),
    CheckConstraint("(attempt_id IS NULL) = (generation IS NULL)", name="attempt_generation"),
)

outbox = Table(
    "outbox",
    metadata,
    _identity("id", primary_key=True),
    _text("project_id"),
    _text("topic"),
    _text("dedupe_key"),
    _json("payload"),
    _time("created_at", now=True),
    _time("done_at", nullable=True),
    _time("failed_at", nullable=True),
    _text("error_code", nullable=True),
    _int("tries", server_default=text("0")),
    UniqueConstraint("project_id", "dedupe_key"),
    _project_fk(),
)
Index("ix_outbox_pending", outbox.c.id, postgresql_where=text("done_at IS NULL AND failed_at IS NULL"))

idempotency_record = Table(
    "idempotency_record",
    metadata,
    _text("actor_id"),
    _text("project_id"),
    _text("operation"),
    _text("key"),
    _text("fingerprint"),
    _int("status_code"),
    _json("response"),
    _time("created_at", now=True),
    PrimaryKeyConstraint("actor_id", "project_id", "operation", "key"),
    _actor_fk(),
    _project_fk(),
    Index(None, "project_id"),
)

repository_profile = Table(
    "repository_profile",
    metadata,
    _text("project_id"),
    _text("ref"),
    Column("can_read", Boolean),
    Column("can_push", Boolean),
    Column("can_open_pr", Boolean),
    _flag("token_stored"),
    _time("token_stored_at", nullable=True),
    _time("token_checked_at", nullable=True),
    _text("token_result", nullable=True),
    _int("revision", server_default=text("1")),
    PrimaryKeyConstraint("project_id", "ref"),
    _project_fk(),
)

repository_binding = Table(
    "repository_binding",
    metadata,
    _text("project_id"),
    _text("id"),
    _big("github_repo_id", nullable=True),
    _text("url"),
    _text("identity"),
    _text("default_branch"),
    _text("profile_ref"),
    _json("permissions"),
    _int("permission_revision"),
    _int("epoch"),
    _int("revision"),
    _text("status"),
    _text("remote_sha", nullable=True),
    _time("refreshed_at", nullable=True),
    _text("refresh_error", nullable=True),
    _time("remote_fetched_at", nullable=True),
    _time("checked_at", nullable=True),
    _text("check_source", nullable=True),
    _text("error_code", nullable=True),
    _text("clone_path", nullable=True),
    _flag("context_stale"),
    _flag("code_map", "true"),
    _time("archived_at", nullable=True),
    PrimaryKeyConstraint("project_id", "id"),
    _project_fk(),
    _fk("repository_profile", "project_id", "profile_ref", to=("project_id", "ref")),
    Index(None, "project_id", "profile_ref"),
    _one_of("status", RepositoryStatus),
    CheckConstraint("revision >= 1 AND permission_revision >= 1 AND epoch >= 0", name="counters"),
    CheckConstraint(
        "refresh_error IS NULL OR refresh_error IN ('network_failed','auth_failed','not_found',"
        "'credential_missing','transport_failed','remote_invalid','clone_invalid','git_failed','refresh_failed','read_required')",
        name="refresh_error",
    ),
)
code_graph = Table(
    "code_graph",
    metadata,
    _text("project_id"),
    _text("repository_id"),
    _text("commit_sha"),
    _text("tree_sha", nullable=True),
    _text("reason"),
    _text("state"),
    _text("error_code", nullable=True),
    _count("attempts"),
    _text("lease_owner", nullable=True),
    _time("lease_expires_at", nullable=True),
    _count("fence"),
    _time("retry_at", nullable=True),
    _time("created_at", now=True),
    _time("updated_at", now=True),
    _time("ready_at", nullable=True),
    _time("default_seen_at", nullable=True),
    _int("code_files", nullable=True),
    _json("omitted", nullable=True),
    _int("inferred_links", nullable=True),
    Column("duration_seconds", Float),
    _big("size_bytes", nullable=True),
    _text("sha256", nullable=True),
    _text("tool_version", nullable=True),
    _text("image_digest", nullable=True),
    PrimaryKeyConstraint("project_id", "repository_id", "commit_sha"),
    ForeignKeyConstraint(
        ("project_id", "repository_id"),
        ("repository_binding.project_id", "repository_binding.id"),
        ondelete="CASCADE",
    ),
    _one_of("reason", ("connected", "base_moved", "task", "manual")),
    _one_of("state", ("queued", "building", "ready", "failed")),
    CheckConstraint("commit_sha ~ '^[0-9a-f]{40}$'", name="commit_sha"),
    CheckConstraint("tree_sha IS NULL OR tree_sha ~ '^[0-9a-f]{40}$'", name="tree_sha"),
    CheckConstraint("attempts >= 0 AND fence >= 0", name="counters"),
)
Index(
    "ix_code_graph_tree",
    code_graph.c.project_id,
    code_graph.c.repository_id,
    code_graph.c.tree_sha,
    code_graph.c.state,
    postgresql_where=code_graph.c.tree_sha.is_not(None),
)
code_graph_request = Table(
    "code_graph_request",
    metadata,
    _text("project_id"),
    _text("repository_id"),
    _text("commit_sha"),
    _text("request_id"),
    PrimaryKeyConstraint("project_id", "repository_id", "commit_sha", "request_id"),
    ForeignKeyConstraint(
        ("project_id", "repository_id", "commit_sha"),
        ("code_graph.project_id", "code_graph.repository_id", "code_graph.commit_sha"),
        ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ("project_id", "request_id"), ("request.project_id", "request.id"), ondelete="CASCADE"
    ),
    Index(None, "project_id", "request_id"),
)
_live = text("archived_at IS NULL")
# Mỗi project một repository còn sống; một repository GitHub không thuộc hai project.
Index("uq_repository_binding_project", repository_binding.c.project_id, unique=True, postgresql_where=_live)
Index("uq_repository_binding_identity", repository_binding.c.identity, unique=True, postgresql_where=_live)
Index(
    "uq_repository_binding_github",
    repository_binding.c.github_repo_id,
    unique=True,
    postgresql_where=text("archived_at IS NULL AND github_repo_id IS NOT NULL"),
)

repository_operation = Table(
    "repository_operation",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("repository_id"),
    _text("action"),
    _text("status"),
    _int("epoch"),
    _text("error_code", nullable=True),
    _text("trace_id", nullable=True),
    _text("previous_status", nullable=True),
    _time("started_at", now=True),
    _time("finished_at", nullable=True),
    _flag("retry_eligible"),
    PrimaryKeyConstraint("project_id", "id"),
    _fk("repository_binding", "project_id", "repository_id"),
    Index(None, "project_id", "repository_id"),
    _one_of("action", RepositoryAction),
    _one_of("status", OperationStatus),
    _one_of("previous_status", RepositoryStatus),
)
Index(
    "uq_repository_operation_running",
    repository_operation.c.project_id,
    repository_operation.c.repository_id,
    unique=True,
    postgresql_where=text("status = 'running'"),
)

audit_log = Table(
    "audit_log",
    metadata,
    _identity("id", primary_key=True),
    _text("actor_id", nullable=True),
    _text("project_id", nullable=True),
    _text("action"),
    _json("detail"),
    _time("at", now=True),
    _actor_fk(),
    _project_fk(),
    Index(None, "actor_id"),
    Index(None, "project_id"),
)

service_state = Table(
    "service_state",
    metadata,
    *_singleton(),
    _flag("paused"),
    _text("pause_reason", nullable=True),
)


retry_grant = Table(
    "retry_grant",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _text("task_id", nullable=True),
    _text("stage_run_id", nullable=True),
    _text("logical_job"),
    _text("cause"),
    _int("ordinal"),
    _time("at", now=True),
    PrimaryKeyConstraint("project_id", "id"),
    UniqueConstraint("project_id", "request_id", "logical_job", "cause", "ordinal"),
    _request_fk(),
    _fk("task", "project_id", "request_id", "task_id"),
    Index(None, "project_id", "request_id", "task_id"),
    _stage_run_fk("stage_run_id"),
    Index(None, "project_id", "request_id", "stage_run_id"),
)
recovery_step = Table(
    "recovery_step",
    metadata,
    _text("project_id"),
    _text("attempt_id"),
    _text("step"),
    _json("result"),
    _time("at", now=True),
    PrimaryKeyConstraint("project_id", "attempt_id", "step"),
    _fk("attempt", "project_id", "attempt_id"),
)
external_operation = Table(
    "external_operation",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _text("kind"),
    _text("base_sha", nullable=True),
    _text("head_sha", nullable=True),
    _text("status"),
    _json("receipt", nullable=True),
    _time("created_at", now=True),
    _time("settled_at", nullable=True),
    PrimaryKeyConstraint("project_id", "id"),
    _request_fk(),
    UniqueConstraint(
        "project_id", "request_id", "kind", "base_sha", "head_sha", postgresql_nulls_not_distinct=True
    ),
    _one_of("status", ("intended", "confirmed", "failed", "unknown")),
)
Index(
    "uq_external_operation_project_merge",
    external_operation.c.project_id,
    unique=True,
    postgresql_where=text("kind = 'merge' AND status IN ('intended', 'unknown')"),
)
worker_heartbeat = Table(
    "worker_heartbeat",
    metadata,
    _text("worker_id", primary_key=True),
    _time("started_at"),
    _time("seen_at"),
    _time("stopped_at", nullable=True),
)
incident = Table(
    "incident",
    metadata,
    _text("id", primary_key=True),
    _text("kind"),
    _text("subject"),
    _time("opened_at", now=True),
    _time("closed_at", nullable=True),
)
Index(
    "uq_incident_open",
    incident.c.kind,
    incident.c.subject,
    unique=True,
    postgresql_where=incident.c.closed_at.is_(None),
)

runtime_profile = Table(
    "runtime_profile",
    metadata,
    _text("id", primary_key=True),
    _text("cli"),
    _text("cli_version"),
    _text("os"),
    _text("backend"),
    _text("binary_sha256"),
    _text("status", server_default=text("'blocked'")),
    _json("report", nullable=True),
    _text("report_digest", nullable=True),
    _time("certified_at", nullable=True),
    _time("enabled_at", nullable=True),
    _int("revision", server_default=text("1")),
    _one_of("status", ("blocked", "certified", "enabled", "disabled")),
    CheckConstraint(
        "status NOT IN ('certified', 'enabled') OR "
        "(report IS NOT NULL AND report_digest IS NOT NULL AND certified_at IS NOT NULL)",
        name="certification",
    ),
)

runtime_probe = Table(
    "runtime_probe",
    metadata,
    _text("profile_id", primary_key=True),
    Column("path_found", Boolean, nullable=False),
    _text("sha256", nullable=True),
    _text("version", nullable=True),
    _text("reason", nullable=True),
    _time("checked_at"),
)

runtime_account = Table(
    "runtime_account",
    metadata,
    _text("id", primary_key=True),
    _text("provider"),
    _text("label"),
    _text("status"),
    _int("epoch", server_default=text("1")),
    _time("created_at", now=True),
    _time("revoked_at", nullable=True),
    _one_of("status", ("active", "revoked")),
    CheckConstraint("status <> 'revoked' OR revoked_at IS NOT NULL", name="revoked_at"),
    _text("kind", nullable=True),
    _text("custom_origin", nullable=True),
    _text("api_path", nullable=True),
    _text("auth_style", nullable=True),
    _count("position"),
    _flag("enabled", "true"),
    _int("max_parallel", server_default=text("2")),
    CheckConstraint("max_parallel BETWEEN 1 AND 4", name="max_parallel"),
    _time("needs_signin_at", nullable=True),
    _text("needs_signin_code", nullable=True),
    _text("credential_version", nullable=True),
    _text("identity_key", nullable=True),
    _int("revision", server_default=text("1")),
    _time("quota_exhausted_at", nullable=True),
    _time("quota_reset_at", nullable=True),
    _time("next_try_at", nullable=True),
    _time("rate_limited_until", nullable=True),
    _text("probe_project_id", nullable=True),
    _text("probe_attempt_id", nullable=True),
    _time("probe_lease_expires_at", nullable=True),
    ForeignKeyConstraint(
        ("probe_project_id", "probe_attempt_id"), ("attempt.project_id", "attempt.id"), use_alter=True
    ),
    Index(None, "probe_project_id", "probe_attempt_id"),
    Index("ix_runtime_account_order", "provider", "position", "id"),
    Index(
        "ix_runtime_account_due", "next_try_at", "id", postgresql_where=text("quota_exhausted_at IS NOT NULL")
    ),
    Index(
        "ix_runtime_account_probe_due",
        "probe_lease_expires_at",
        postgresql_where=text("probe_attempt_id IS NOT NULL"),
    ),
    Index(
        "uq_runtime_account_identity",
        "provider",
        "identity_key",
        unique=True,
        postgresql_where=text("status <> 'revoked' AND identity_key IS NOT NULL"),
    ),
    CheckConstraint(
        (
            "kind IS NULL OR (provider = 'anthropic' AND kind IN "
            "('api_key','claude_login')) OR (provider = 'anthropic' AND kind = 'setup_token' "
            "AND status = 'revoked') OR (provider = 'openai' AND kind IN "
            "('chatgpt','api_key'))"
        ),
        name="kind_provider",
    ),
    CheckConstraint(
        (
            "(custom_origin IS NULL AND api_path IS NULL) OR (custom_origin IS NOT NULL "
            "AND api_path IS NOT NULL AND kind IS NOT NULL AND kind = 'api_key')"
        ),
        name="custom_pair",
    ),
    CheckConstraint(
        ("custom_origin ~ '^https://([a-z0-9]([a-z0-9.-]*[a-z0-9])?|\\[[0-9a-f:]+\\])(:[1-9][0-9]{0,4})?$'"),
        name="custom_origin",
    ),
    CheckConstraint(r"api_path ~ '^/[^?#[:space:]\\]*$' AND api_path !~ '^//'", name="api_path"),
    CheckConstraint(
        (
            "auth_style IS NULL OR (kind IS NOT NULL AND kind = 'api_key' AND provider = "
            "'anthropic' AND auth_style IN ('x_api_key','bearer'))"
        ),
        name="auth_style",
    ),
    CheckConstraint("(needs_signin_at IS NULL) = (needs_signin_code IS NULL)", name="signin_pair"),
    CheckConstraint(
        "credential_version IS NULL OR length(credential_version) > 0", name="credential_version"
    ),
    CheckConstraint("identity_key IS NULL OR length(identity_key) > 0", name="identity_key"),
    CheckConstraint("revision >= 1 AND epoch >= 1 AND position >= 0", name="revision"),
    CheckConstraint(
        ("num_nonnulls(probe_project_id,probe_attempt_id,probe_lease_expires_at) IN (0,3)"), name="probe_pair"
    ),
    CheckConstraint(
        (
            "(quota_exhausted_at IS NULL AND quota_reset_at IS NULL AND next_try_at IS "
            "NULL) OR (quota_exhausted_at IS NOT NULL AND next_try_at IS NOT NULL)"
        ),
        name="quota_pair",
    ),
)

runtime_attempt = Table(
    "runtime_attempt",
    metadata,
    _text("project_id", primary_key=True),
    _text("attempt_id", primary_key=True),
    _text("profile_id"),
    _text("account_id", nullable=True),
    _int("account_epoch", nullable=True),
    _text("container_name"),
    _text("container_id", nullable=True),
    _time("container_started_at", nullable=True),
    _int("ack_seq", server_default=text("0")),
    _int("exit_code", nullable=True),
    _text("extinction", nullable=True),
    _time("created_at", now=True),
    _time("closed_at", nullable=True),
    _fk("attempt", "project_id", "attempt_id"),
    _fk("runtime_profile", "profile_id"),
    _fk("runtime_account", "account_id"),
    UniqueConstraint("container_name"),
    _one_of("extinction", ("confirmed", "survivors", "unknown")),
    CheckConstraint(
        "closed_at IS NULL OR (extinction IS NOT NULL AND extinction = 'confirmed')", name="closed_at"
    ),
    Index("ix_runtime_attempt_open", "created_at", postgresql_where=text("closed_at IS NULL")),
    Index(None, "profile_id"),
    Index(None, "account_id"),
    _text("cli", nullable=True),
    _text("model", nullable=True),
    _text("route_reason", nullable=True),
    _text("route_rule_version", nullable=True),
    CheckConstraint(
        (
            "num_nonnulls(cli,model,route_reason,route_rule_version) = 0 OR "
            "(num_nonnulls(cli,model,route_reason,route_rule_version,account_id,account_epoch)"
            " = 6 AND cli IN ('claude','codex') AND account_epoch >= 1)"
        ),
        name="route_pair",
    ),
)

context_manifest = Table(
    "context_manifest",
    metadata,
    _text("project_id"),
    _text("attempt_id"),
    _text("request_id"),
    _text("stage_run_id"),
    _text("stage_id"),
    _int("policy_epoch", nullable=True),
    _text("status"),
    _text("reason", nullable=True),
    _text("base_sha"),
    _text("config_digest"),
    _text("manifest_digest"),
    _text("pack_sha256"),
    _text("prompt_digest", nullable=True),
    _big("estimated_tokens"),
    _big("window_tokens"),
    _json("manifest"),
    _json("parts"),
    _json("dropped"),
    _time("created_at", now=True),
    PrimaryKeyConstraint("project_id", "attempt_id"),
    _fk("attempt", "project_id", "stage_run_id", "attempt_id"),
    _stage_run_fk("stage_run_id"),
    _one_of("status", ("compiled", "blocked")),
    CheckConstraint("(status = 'blocked') = (reason IS NOT NULL)", name="reason"),
    CheckConstraint("(status = 'compiled') = (prompt_digest IS NOT NULL)", name="prompt_digest"),
    CheckConstraint("estimated_tokens >= 0 AND window_tokens > 0", name="tokens"),
    CheckConstraint("policy_epoch IS NULL OR policy_epoch >= 0", name="policy_epoch"),
    *(
        CheckConstraint(f"octet_length({name}::text) <= 1048576", name=f"{name}_size")
        for name in ("manifest", "parts", "dropped")
    ),
    Index(None, "project_id", "request_id", "created_at", "attempt_id"),
    Index(None, "project_id", "stage_run_id", "attempt_id"),
    Index(None, "project_id", "request_id", "stage_run_id"),
)

tool_output = Table(
    "tool_output",
    metadata,
    _text("project_id"),
    _text("attempt_id"),
    _text("sha256"),
    _big("size_bytes"),
    _time("created_at", now=True),
    PrimaryKeyConstraint("project_id", "attempt_id", "sha256"),
    _fk("attempt", "project_id", "attempt_id"),
    CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
    CheckConstraint("size_bytes >= 0", name="size_bytes"),
    Index(None, "sha256"),
)

ui_baseline = Table(
    "ui_baseline",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _text("source"),
    _text("base_sha"),
    _json("environment"),
    _text("environment_digest"),
    _text("digest"),
    _time("created_at", now=True),
    PrimaryKeyConstraint("project_id", "id"),
    _request_fk(),
    UniqueConstraint("project_id", "request_id", "digest"),
    _one_of("source", ("design", "provided", "base")),
    CheckConstraint("base_sha ~ '^[0-9a-f]{40}$'", name="base_sha"),
    CheckConstraint("environment_digest ~ '^[0-9a-f]{64}$'", name="environment_digest"),
    CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="digest"),
    CheckConstraint("octet_length(environment::text) <= 16384", name="environment_size"),
)

ui_baseline_image = Table(
    "ui_baseline_image",
    metadata,
    _text("project_id"),
    _text("baseline_id"),
    _text("key"),
    _text("sha256"),
    _big("size_bytes"),
    _int("width"),
    _int("height"),
    PrimaryKeyConstraint("project_id", "baseline_id", "key"),
    _fk("ui_baseline", "project_id", "baseline_id"),
    CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
    CheckConstraint("size_bytes BETWEEN 1 AND 8388608", name="size_bytes"),
    CheckConstraint("width > 0 AND height > 0 AND width::bigint * height <= 40000000", name="dimensions"),
    CheckConstraint("length(key) <= 2000", name="key"),
    Index(None, "sha256"),
)

preview = Table(
    "preview",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _text("install_id"),
    _text("target"),
    _text("gate_run_id"),
    _int("gate_revision"),
    _int("request_revision"),
    _text("commit_sha"),
    _text("artifact_id"),
    _text("source_digest"),
    _text("token_digest"),
    _text("mode"),
    _text("status"),
    _text("reason", nullable=True),
    _time("created_at", now=True),
    _time("expires_at"),
    _time("closed_at", nullable=True),
    PrimaryKeyConstraint("project_id", "id"),
    UniqueConstraint("id"),
    _request_fk(),
    _fk("gate", "project_id", "gate_run_id", to=("project_id", "gate_run_id")),
    _fk("artifact", "project_id", "request_id", "artifact_id"),
    CheckConstraint("id ~ '^[a-z0-9]{16}$'", name="id"),
    CheckConstraint("target IN ('design', 'candidate')", name="target"),
    CheckConstraint("mode IN ('route', 'storybook', 'static_html')", name="mode"),
    CheckConstraint("status IN ('requested', 'building', 'ready', 'closed', 'failed')", name="status"),
    CheckConstraint("gate_revision >= 1 AND request_revision >= 1", name="revisions"),
    CheckConstraint("commit_sha ~ '^[a-f0-9]{40}$'", name="commit_sha"),
    CheckConstraint("source_digest ~ '^[a-f0-9]{64}$' AND token_digest ~ '^[a-f0-9]{64}$'", name="digests"),
    CheckConstraint(
        "expires_at > created_at AND expires_at <= created_at + interval '30 minutes'", name="expiry"
    ),
    CheckConstraint(
        "(status IN ('closed', 'failed') AND closed_at IS NOT NULL AND reason IS NOT NULL) OR "
        "(status IN ('requested', 'building', 'ready') AND closed_at IS NULL AND reason IS NULL)",
        name="closed_fields",
    ),
    Index(None, "project_id", "request_id", "artifact_id"),
    Index(None, "project_id", "gate_run_id"),
    Index(None, "install_id", "status"),
)
Index(
    "uq_preview_open_gate",
    preview.c.project_id,
    preview.c.gate_run_id,
    unique=True,
    postgresql_where=text("status IN ('requested', 'building', 'ready')"),
)

bootstrap_intent = Table(
    "bootstrap_intent",
    metadata,
    _text("id", primary_key=True),
    _text("template_id"),
    _text("template_version"),
    _text("profile"),
    _json("options"),
    _text("preview_digest"),
    _text("owner_login"),
    _text("name"),
    _text("visibility"),
    _text("default_branch"),
    _text("seed_path"),
    _text("seed_digest"),
    _big("seed_size"),
    _texts("allowed_operations"),
    _text("actor_id"),
    _text("command_key"),
    _time("created_at", now=True),
    _text("status"),
    _text("stop_code", nullable=True),
    _actor_fk(),
    UniqueConstraint("actor_id", "command_key"),
    _one_of("visibility", ("private", "public")),
    _one_of("status", ("agreed", "active", "done", "stopped")),
    CheckConstraint("seed_size >= 0", name="seed_size"),
    CheckConstraint(
        "allowed_operations <@ ARRAY['create_repository','create_seed']::text[]",
        name="allowed_operations",
    ),
    Index(None, "actor_id"),
)
Index(
    "uq_bootstrap_intent_live_target",
    func.lower(bootstrap_intent.c.owner_login),
    func.lower(bootstrap_intent.c.name),
    unique=True,
    postgresql_where=text("status <> 'stopped'"),
)

bootstrap_operation = Table(
    "bootstrap_operation",
    metadata,
    _text("intent_id", primary_key=True),
    _text("kind", primary_key=True),
    _text("status"),
    _json("receipt", nullable=True),
    _time("created_at", now=True),
    _time("settled_at", nullable=True),
    _fk("bootstrap_intent", "intent_id"),
    _one_of("kind", ("create_repository", "create_seed")),
    _one_of("status", ("intended", "confirmed", "failed", "unknown")),
)

bootstrap_link = Table(
    "bootstrap_link",
    metadata,
    _text("intent_id", primary_key=True),
    _text("project_id"),
    _text("request_id", nullable=True),
    _text("actor_id"),
    _text("command_key"),
    _time("created_at", now=True),
    _fk("bootstrap_intent", "intent_id"),
    _project_fk(),
    _fk("request", "project_id", "request_id"),
    _actor_fk(),
    UniqueConstraint("project_id"),
    UniqueConstraint("request_id"),
    UniqueConstraint("actor_id", "command_key"),
    Index(None, "project_id", "request_id"),
)

evaluation_run = Table(
    "evaluation_run",
    metadata,
    _text("id", primary_key=True),
    _identity("seq"),
    _text("case_id"),
    _text("case_version"),
    _text("case_digest"),
    _text("split"),
    _text("workflow", nullable=True),
    _text("subject_version"),
    _json("subject"),
    _text("evidence_kind"),
    _text("rubric_version", nullable=True),
    _json("scorecard", nullable=True),
    _text("verdict"),
    _text("reason", nullable=True),
    _text("project_id", nullable=True),
    _text("request_id", nullable=True),
    _text("attempt_id", nullable=True),
    _time("recorded_at"),
    _time("created_at", now=True),
    UniqueConstraint("seq"),
    _fk("request", "project_id", "request_id"),
    _fk("attempt", "project_id", "attempt_id"),
    _one_of("split", ("train", "holdout")),
    _one_of("evidence_kind", ("contract", "simulated", "live")),
    _one_of("verdict", ("blocked", "failed", "incomplete", "passed")),
    CheckConstraint(
        "id ~ '^[0-9a-f]{64}$' AND case_digest ~ '^[0-9a-f]{64}$' AND subject_version ~ '^[0-9a-f]{64}$'",
        name="digests",
    ),
    CheckConstraint("(scorecard IS NULL) = (rubric_version IS NULL)", name="scorecard"),
    CheckConstraint(
        "(project_id IS NULL) = (request_id IS NULL) AND (project_id IS NULL) = (attempt_id IS NULL)",
        name="origin",
    ),
    Index("ix_evaluation_run_latest", "case_id", "case_version", "evidence_kind", "recorded_at", "seq"),
    Index(None, "subject_version"),
    Index(None, "project_id", "request_id"),
    Index(None, "project_id", "attempt_id"),
)

evaluation_receipt = Table(
    "evaluation_receipt",
    metadata,
    _text("id", primary_key=True),
    _identity("seq"),
    _text("kind"),
    _text("profile", nullable=True),
    _text("commit_sha", nullable=True),
    _json("payload"),
    _time("created_at", now=True),
    UniqueConstraint("seq"),
    _one_of("kind", ("release", "readiness", "office")),
    CheckConstraint("id ~ '^[0-9a-f]{64}$'", name="id"),
    CheckConstraint(
        "(kind = 'office') = (profile IS NULL) AND (kind = 'office') = (commit_sha IS NULL)", name="target"
    ),
    Index("ix_evaluation_receipt_kind_commit_sha", "kind", "commit_sha", "seq"),
)

evaluation_version = Table(
    "evaluation_version",
    metadata,
    _text("scope"),
    _big("revision"),
    _text("subject_version"),
    _json("subject"),
    _text("snapshot_version", nullable=True),
    _json("share_confirmation", nullable=True),
    Column("unevaluated", Boolean, nullable=True),
    _fk("agent_snapshot", "snapshot_version", to=("version",)),
    Index(None, "snapshot_version"),
    CheckConstraint("snapshot_version = subject_version", name="snapshot_version"),
    CheckConstraint("jsonb_typeof(share_confirmation) = 'object'", name="share_confirmation"),
    _text("action"),
    _text("profile"),
    _text("reason"),
    _text("actor_id"),
    _text("command_key"),
    _texts("receipt_ids"),
    _texts("run_ids"),
    _time("created_at", now=True),
    PrimaryKeyConstraint("scope", "revision"),
    _actor_fk(),
    UniqueConstraint("actor_id", "command_key"),
    _one_of("scope", ("global",)),
    CheckConstraint("revision > 0", name="revision"),
    CheckConstraint("subject_version ~ '^[0-9a-f]{64}$'", name="subject_version"),
    _one_of("action", ("activate", "rollback")),
    CheckConstraint("length(reason) BETWEEN 1 AND 500 AND reason ~ '[^[:space:]]'", name="reason"),
    Index(None, "actor_id"),
)

_REVOKE_REASONS = ("rights", "outdated")

knowledge_source = Table(
    "knowledge_source",
    metadata,
    _text("id", primary_key=True),
    # NULL: dùng chung cho mọi project.
    _text("project_id", nullable=True),
    _text("key"),
    _text("kind"),
    _text("owner_id"),
    _texts("stacks"),
    _text("version_low", nullable=True),
    _text("version_high", nullable=True),
    _text("served_version_id", nullable=True),
    _int("revision", server_default=text("1")),
    _time("revoked_at", nullable=True),
    _text("revoked_reason", nullable=True),
    _text("revoked_by", nullable=True),
    _time("created_at", now=True),
    _project_fk(),
    _fk("actor", "owner_id", to=("id",)),
    _fk("actor", "revoked_by", to=("id",)),
    ForeignKeyConstraint(
        ["id", "served_version_id"],
        ["knowledge_version.source_id", "knowledge_version.id"],
        name="fk_knowledge_source_id_served_version_id",
        use_alter=True,
    ),
    UniqueConstraint("project_id", "key"),
    _one_of("kind", ("corpus", "lesson", "promoted")),
    CheckConstraint(
        "(kind <> 'lesson' OR project_id IS NOT NULL) AND (kind <> 'promoted' OR project_id IS NULL)",
        name="scope",
    ),
    CheckConstraint("(version_low IS NULL) = (version_high IS NULL)", name="version_range"),
    CheckConstraint("revision >= 1", name="revision"),
    _one_of("revoked_reason", _REVOKE_REASONS),
    CheckConstraint(
        "(revoked_at IS NULL) = (revoked_reason IS NULL) AND (revoked_at IS NULL) = (revoked_by IS NULL)"
        " AND (revoked_at IS NULL OR served_version_id IS NULL)",
        name="revoked",
    ),
    Index(None, "owner_id"),
    Index(None, "revoked_by"),
    Index(None, "id", "served_version_id"),
)
Index(
    "uq_knowledge_source_shared_key",
    knowledge_source.c.key,
    unique=True,
    postgresql_where=knowledge_source.c.project_id.is_(None),
)

knowledge_version = Table(
    "knowledge_version",
    metadata,
    _text("id", primary_key=True),
    _text("source_id"),
    _int("number"),
    _text("parent_id", nullable=True),
    _text("title"),
    _texts("tags"),
    _text("body"),
    _text("digest"),
    _text("status", server_default=text("'draft'")),
    # Vì sao bản chờ duyệt cần xem kỹ, ví dụ trái một rule đã duyệt.
    _text("hold_reason", nullable=True),
    _int("revision", server_default=text("1")),
    _time("created_at", now=True),
    _fk("knowledge_source", "source_id", to=("id",)),
    _fk("knowledge_version", "parent_id", to=("id",)),
    UniqueConstraint("source_id", "number"),
    UniqueConstraint("source_id", "id"),
    UniqueConstraint("id", "digest"),
    CheckConstraint("number >= 1 AND revision >= 1", name="number"),
    CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="digest"),
    CheckConstraint("title ~ '[^[:space:]]' AND body ~ '[^[:space:]]'", name="content"),
    _one_of("status", ("draft", "pending", "approved", "published", "revoked")),
    CheckConstraint(
        "length(hold_reason) BETWEEN 1 AND 500 AND hold_reason ~ '[^[:space:]]'", name="hold_reason"
    ),
    Index(None, "parent_id"),
)

knowledge_origin = Table(
    "knowledge_origin",
    metadata,
    _identity("seq", primary_key=True),
    _text("version_id"),
    _text("path", nullable=True),
    _text("project_id", nullable=True),
    _text("request_id", nullable=True),
    _text("merge_sha", nullable=True),
    # Không có khóa ngoại: retention được xóa artifact cũ, nguồn gốc vẫn giữ mã của nó.
    _text("artifact_id", nullable=True),
    _time("created_at", now=True),
    _fk("knowledge_version", "version_id", to=("id",)),
    _fk("request", "project_id", "request_id"),
    UniqueConstraint(
        "version_id",
        "project_id",
        "request_id",
        "merge_sha",
        "artifact_id",
        name="uq_knowledge_origin_merge",
    ),
    CheckConstraint("merge_sha ~ '^[0-9a-f]{40}$'", name="merge_sha"),
    CheckConstraint(
        "num_nonnulls(project_id, request_id, merge_sha, artifact_id)"
        " = CASE WHEN path IS NULL THEN 4 ELSE 0 END",
        name="kind",
    ),
    Index(None, "project_id", "request_id"),
)

knowledge_learn_run = Table(
    "knowledge_learn_run",
    metadata,
    _text("project_id"),
    _text("request_id"),
    _text("merge_sha"),
    _text("analyser_version"),
    _time("created_at", now=True),
    PrimaryKeyConstraint("project_id", "request_id", "merge_sha", "analyser_version"),
    _request_fk(),
    CheckConstraint("merge_sha ~ '^[0-9a-f]{40}$'", name="merge_sha"),
)

knowledge_use = Table(
    "knowledge_use",
    metadata,
    _text("project_id"),
    _text("attempt_id"),
    _text("version_id"),
    _text("digest"),
    _time("created_at", now=True),
    PrimaryKeyConstraint("project_id", "attempt_id", "version_id"),
    _fk("attempt", "project_id", "attempt_id"),
    _fk("knowledge_version", "version_id", "digest", to=("id", "digest")),
    Index(None, "version_id", "digest"),
)

knowledge_decision = Table(
    "knowledge_decision",
    metadata,
    _identity("seq", primary_key=True),
    _text("version_id"),
    _text("digest"),
    _int("revision"),
    _text("action"),
    _text("actor_id"),
    _text("revoke_reason", nullable=True),
    _text("evaluation_run_id", nullable=True),
    _flag("accepted_unmeasured"),
    _time("created_at", now=True),
    _fk("knowledge_version", "version_id", "digest", to=("id", "digest")),
    _actor_fk(),
    _fk("evaluation_run", "evaluation_run_id", to=("id",)),
    CheckConstraint("revision >= 1", name="revision"),
    _one_of("action", ("approve", "publish", "revoke")),
    _one_of("revoke_reason", _REVOKE_REASONS),
    CheckConstraint("(action = 'revoke') = (revoke_reason IS NOT NULL)", name="revoked"),
    CheckConstraint(
        "(action = 'publish') = ((evaluation_run_id IS NOT NULL) <> accepted_unmeasured)"
        " AND (action = 'publish' OR NOT accepted_unmeasured)",
        name="measured",
    ),
    Index(None, "version_id", "digest"),
    Index(None, "actor_id"),
    Index(None, "evaluation_run_id"),
)


runtime_box_key = Table(
    "runtime_box_key",
    metadata,
    *_singleton(),
    _text("key_id", unique=True),
    Column("public_key", LargeBinary, nullable=False),
    _time("created_at", now=True),
    CheckConstraint("length(key_id) > 0", name="key_id"),
    CheckConstraint("octet_length(public_key) = 32", name="public_key"),
)

# K19: trạng thái tài khoản và bằng chứng dùng chung giữa API và worker.
runtime_account_model = Table(
    "runtime_account_model",
    metadata,
    _text("account_id"),
    _text("model"),
    _text("status", server_default=text("'not_checked'")),
    _flag("allowed", "false"),
    _text("source", nullable=True),
    _time("checked_at", nullable=True),
    PrimaryKeyConstraint("account_id", "model"),
    _fk("runtime_account", "account_id"),
    _one_of("status", ("available", "not_allowed", "not_checked")),
    CheckConstraint(
        ("(source IS NULL) = (checked_at IS NULL) AND (status = 'not_checked' OR checked_at IS NOT NULL)"),
        name="checked_pair",
    ),
)

runtime_cli_settings = Table(
    "runtime_cli_settings",
    metadata,
    _text("cli", primary_key=True),
    _flag("auto_switch", "true"),
    _int("revision", server_default=text("1")),
    _one_of("cli", ("claude", "codex")),
    CheckConstraint("revision >= 1", name="revision"),
)

runtime_account_import = Table(
    "runtime_account_import",
    metadata,
    _text("provider", primary_key=True),
    _time("imported_at", now=True),
    _text("account_id", nullable=True),
    _fk("runtime_account", "account_id"),
    Index(None, "account_id"),
    _one_of("provider", ("anthropic", "openai")),
)

logical_step_account = Table(
    "logical_step_account",
    metadata,
    _text("project_id"),
    _text("request_id"),
    _int("plan_version", server_default=text("0")),
    _int("step_index"),
    _text("stage_id"),
    _text("pinned_cli"),
    _text("pinned_account_id", nullable=True),
    _int("round_no", server_default=text("1")),
    _count("quota_retries"),
    _time("waiting_since", nullable=True),
    PrimaryKeyConstraint("project_id", "request_id", "plan_version", "step_index"),
    _request_fk(),
    _fk("runtime_account", "pinned_account_id"),
    Index(None, "pinned_account_id"),
    _one_of("pinned_cli", ("claude", "codex")),
    CheckConstraint(
        "plan_version >= 0 AND step_index >= 0 AND round_no >= 1 AND quota_retries >= 0", name="counters"
    ),
    Index(
        "ix_logical_step_account_waiting",
        "pinned_account_id",
        "waiting_since",
        "project_id",
        "request_id",
        "plan_version",
        "step_index",
    ),
)

logical_step_account_tried = Table(
    "logical_step_account_tried",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    _text("model", nullable=True),
    _text("project_id"),
    _text("request_id"),
    _int("plan_version", server_default=text("0")),
    _int("step_index"),
    _int("round_no"),
    _text("account_id"),
    _time("tried_at", now=True),
    UniqueConstraint(
        "project_id",
        "request_id",
        "plan_version",
        "step_index",
        "round_no",
        "account_id",
        "model",
        name="uq_logical_step_account_tried_choice",
        postgresql_nulls_not_distinct=True,
    ),
    _fk(
        "logical_step_account",
        "project_id",
        "request_id",
        "plan_version",
        "step_index",
        to=("project_id", "request_id", "plan_version", "step_index"),
    ),
    _fk("runtime_account", "account_id"),
    Index(None, "account_id"),
    CheckConstraint("round_no >= 1", name="round_no"),
)

attempt_quota_outcome = Table(
    "attempt_quota_outcome",
    metadata,
    _text("project_id"),
    _text("attempt_id"),
    _int("generation"),
    _text("kind"),
    _time("reset_at", nullable=True),
    _text("source_code"),
    _text("account_id"),
    _int("account_epoch"),
    _time("recorded_at", now=True),
    _text("consumed_by_decision_id", nullable=True),
    _time("consumed_at", nullable=True),
    PrimaryKeyConstraint("project_id", "attempt_id", "generation"),
    _fk("attempt", "project_id", "attempt_id", "generation", to=("project_id", "id", "generation")),
    _fk("runtime_account", "account_id"),
    Index(None, "account_id"),
    _fk("manager_decision", "project_id", "consumed_by_decision_id"),
    Index(None, "project_id", "consumed_by_decision_id"),
    _one_of("kind", ("quota", "rate_limit", "auth", "model_not_allowed", "unknown", "available")),
    CheckConstraint("generation >= 0 AND account_epoch >= 1", name="counters"),
    CheckConstraint("reset_at IS NULL OR kind IN ('quota','rate_limit')", name="reset_kind"),
    CheckConstraint("(consumed_by_decision_id IS NULL) = (consumed_at IS NULL)", name="consumed_pair"),
    Index(
        "ix_attempt_quota_outcome_pending",
        "recorded_at",
        postgresql_where=text("consumed_by_decision_id IS NULL"),
    ),
)

runtime_account_draft = Table(
    "runtime_account_draft",
    metadata,
    _text("id", primary_key=True),
    _text("owner_id"),
    _text("account_id", nullable=True),
    _text("purpose", server_default=text("'save'")),
    _int("revision", server_default=text("1")),
    _text("fingerprint"),
    _text("credential_version"),
    Column("credential_ciphertext", LargeBinary, nullable=True),
    _text("encryption_key_id", nullable=True),
    _json("form"),
    _text("state", server_default=text("'pending'")),
    _text("result_code", nullable=True),
    Column(
        "result",
        JSONB,
        nullable=True,
        comment="Chỉ mã, kết quả và tên model; không chứa câu trả lời khác.",
    ),
    _int("checked_revision", nullable=True),
    _text("checked_fingerprint", nullable=True),
    _time("consumed_at", nullable=True),
    _time("created_at", now=True),
    Column(
        "expires_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now() + interval '10 minutes'"),
    ),
    _text("worker_id", nullable=True),
    _time("lease_expires_at", nullable=True),
    _fk("actor", "owner_id"),
    _fk("runtime_account", "account_id"),
    Index(None, "account_id"),
    _one_of("purpose", ("save", "check", "models")),
    CheckConstraint(
        "purpose = 'save' OR (account_id IS NOT NULL AND state NOT IN ('saving','saved'))",
        name="purpose_account",
    ),
    CheckConstraint(
        "result IS NULL OR (jsonb_typeof(result) = 'object' AND octet_length(re"
        "sult::text) <= 65536 AND result - ARRAY['lines','models']::text[] = '{"
        "}'::jsonb)",
        name="result",
    ),
    Index(None, "owner_id"),
    _one_of("state", ("pending", "checking", "checked", "saving", "saved", "failed", "expired", "cancelled")),
    CheckConstraint(
        "revision >= 1 AND length(fingerprint) > 0 AND length(credential_version) > 0", name="revision"
    ),
    CheckConstraint(
        "expires_at > created_at AND expires_at <= created_at + interval '10 minutes'", name="expiry"
    ),
    CheckConstraint("(credential_ciphertext IS NULL) = (encryption_key_id IS NULL)", name="ciphertext_pair"),
    CheckConstraint(
        "(credential_ciphertext IS NULL OR octet_length(credential_ciphertext) > 0) AND "
        "(CASE WHEN state IN ('saved','failed','expired','cancelled') OR (state"
        " = 'checked' AND purpose IN ('check','models')) THEN credential_cipher"
        "text IS NULL WHEN account_id IS NULL THEN credential_ciphertext IS NOT"
        " NULL ELSE true END)",
        name="ciphertext_cleared",
    ),
    CheckConstraint(
        (
            "state NOT IN ('checked','saving','saved') OR (checked_revision IS NOT NULL "
            "AND checked_fingerprint IS NOT NULL AND result_code IS NOT NULL)"
        ),
        name="checked",
    ),
    CheckConstraint(
        (
            "(state IN ('saving','saved')) = (consumed_at IS NOT NULL) OR state IN "
            "('failed','expired','cancelled')"
        ),
        name="consumed",
    ),
    CheckConstraint("(worker_id IS NULL) = (lease_expires_at IS NULL)", name="lease_pair"),
    CheckConstraint(
        (
            "jsonb_typeof(form) = 'object' AND form - "
            "ARRAY['provider','kind','label','custom_origin','api_path','auth_style"
            "','models']::text[]"
            " = '{}'::jsonb"
        ),
        name="form",
    ),
    Index("ix_runtime_account_draft_due", "state", "expires_at", "lease_expires_at"),
)

runtime_account_save_intent = Table(
    "runtime_account_save_intent",
    metadata,
    _text("id", primary_key=True),
    _text("draft_id"),
    _text("owner_id"),
    _int("draft_revision"),
    _text("draft_fingerprint"),
    _text("account_id", nullable=True),
    _text("target_account_id"),
    _text("credential_version"),
    _text("state", server_default=text("'intended'")),
    _text("worker_id", nullable=True),
    _time("lease_expires_at", nullable=True),
    _time("created_at", now=True),
    _time("completed_at", nullable=True),
    _text("result_code", nullable=True),
    UniqueConstraint("draft_id"),
    _fk("runtime_account_draft", "draft_id"),
    _fk("actor", "owner_id"),
    Index(None, "owner_id"),
    _fk("runtime_account", "account_id"),
    Index(None, "account_id"),
    CheckConstraint(
        "target_account_id ~ '^[0-9a-f]{32}$' AND (account_id IS NULL OR (targe"
        "t_account_id IS NOT NULL AND account_id = target_account_id))",
        name="target_account",
    ),
    Index(
        "ix_runtime_account_save_intent_target_open",
        "target_account_id",
        unique=True,
        postgresql_where=text("state IN ('intended','file_written')"),
    ),
    _one_of("state", ("intended", "file_written", "confirmed", "failed")),
    CheckConstraint(
        ("draft_revision >= 1 AND length(draft_fingerprint) > 0 AND length(credential_version) > 0"),
        name="revision",
    ),
    CheckConstraint(
        (
            "(state IN ('confirmed','failed')) = (completed_at IS NOT NULL) AND (state <>"
            " 'confirmed' OR account_id IS NOT NULL)"
        ),
        name="completed_pair",
    ),
    CheckConstraint("(worker_id IS NULL) = (lease_expires_at IS NULL)", name="lease_pair"),
    Index("ix_runtime_account_save_intent_due", "state", "lease_expires_at", "created_at"),
)

runtime_signin_session = Table(
    "runtime_signin_session",
    metadata,
    _text("id", primary_key=True),
    _text("owner_id"),
    _text("account_id", nullable=True),
    _text("target_account_id", nullable=True),
    _int("revision", server_default=text("1")),
    _text("cli"),
    _text("method"),
    _text("label"),
    _text("draft_id", nullable=True),
    _int("draft_revision", nullable=True),
    _text("draft_fingerprint", nullable=True),
    _text("state", server_default=text("'starting'")),
    _text("checked_link", nullable=True),
    _text("device_code", nullable=True),
    Column("pasted_code_ciphertext", LargeBinary, nullable=True),
    _text("encryption_key_id", nullable=True),
    _time("created_at", now=True),
    _time("expires_at"),
    _text("worker_id", nullable=True),
    _time("lease_expires_at", nullable=True),
    _text("result_code", nullable=True),
    _fk("actor", "owner_id"),
    _fk("runtime_account", "account_id"),
    Index(None, "account_id"),
    CheckConstraint(
        "(target_account_id IS NULL OR target_account_id ~ '^[0-9a-f]{32}$') AN"
        "D (state NOT IN ('checking','signed_in') OR target_account_id IS NOT N"
        "ULL) AND (account_id IS NULL OR (target_account_id IS NOT NULL AND acc"
        "ount_id = target_account_id))",
        name="target_account",
    ),
    CheckConstraint(
        "device_code IS NULL OR (cli = 'codex' AND device_code ~ '^[A-Z0-9-]{4,32}$')", name="device_code"
    ),
    Index(
        "ix_runtime_signin_session_target_open",
        "target_account_id",
        postgresql_where=text("state IN ('starting','waiting','checking')"),
    ),
    Index(None, "owner_id"),
    _fk("runtime_account_draft", "draft_id"),
    Index(None, "draft_id"),
    _one_of("cli", ("claude", "codex")),
    CheckConstraint(
        "(cli = 'codex' AND method IN ('device','browser')) OR "
        "(cli = 'claude' AND method IN ('device','browser','paste'))",
        name="method",
    ),
    _one_of("state", ("starting", "waiting", "checking", "signed_in", "expired", "failed", "cancelled")),
    CheckConstraint("revision >= 1", name="revision"),
    CheckConstraint("num_nonnulls(draft_id,draft_revision,draft_fingerprint) IN (0,3)", name="draft_pair"),
    CheckConstraint(
        (
            "expires_at > created_at AND expires_at <= created_at + CASE WHEN cli = "
            "'claude' THEN interval '10 minutes' ELSE interval '15 minutes' END"
        ),
        name="expiry",
    ),
    CheckConstraint(r"checked_link ~ '^https://[^/@?#[:space:]]+(/[^[:space:]]*)?$'", name="link"),
    CheckConstraint(
        ("(pasted_code_ciphertext IS NULL) = (encryption_key_id IS NULL)"),
        name="ciphertext_pair",
    ),
    CheckConstraint(
        (
            "state IN ('starting','waiting','checking') OR (device_code IS "
            "NULL AND pasted_code_ciphertext IS NULL AND encryption_key_id IS NULL)"
        ),
        name="ciphertext_cleared",
    ),
    CheckConstraint("(worker_id IS NULL) = (lease_expires_at IS NULL)", name="lease_pair"),
    Index(
        "uq_runtime_signin_session_open",
        text("(true)"),
        unique=True,
        postgresql_where=text("state IN ('starting','waiting','checking')"),
    ),
    Index("ix_runtime_signin_session_due", "state", "expires_at", "lease_expires_at"),
)


agent_snapshot = Table(
    "agent_snapshot",
    metadata,
    _text("version", primary_key=True),
    _text("base_version"),
    _text("content_digest"),
    _json("content"),
    _json("subject"),
    _text("origin"),
    _time("created_at", now=True),
    CheckConstraint("version ~ '^[0-9a-f]{64}$'", name="version"),
    CheckConstraint("base_version ~ '^[0-9a-f]{64}$'", name="base_version"),
    CheckConstraint("content_digest ~ '^[0-9a-f]{64}$'", name="content_digest"),
    CheckConstraint("jsonb_typeof(content) = 'object'", name="content"),
    CheckConstraint("jsonb_typeof(subject) = 'object'", name="subject"),
    _one_of("origin", ("installed", "edited")),
)

agent_draft = Table(
    "agent_draft",
    metadata,
    _text("id", primary_key=True),
    _int("revision", server_default=text("1")),
    _text("base_version"),
    _json("changes"),
    _text("state", server_default=text("'open'")),
    _text("checked_digest", nullable=True),
    _json("check_result", nullable=True),
    _text("author_id"),
    _time("created_at", now=True),
    _time("updated_at", now=True),
    _fk("agent_snapshot", "base_version", to=("version",)),
    _fk("actor", "author_id", to=("id",)),
    Index(None, "base_version"),
    Index(None, "author_id"),
    CheckConstraint("revision >= 1", name="revision"),
    CheckConstraint("jsonb_typeof(changes) = 'object'", name="changes"),
    CheckConstraint("checked_digest ~ '^[0-9a-f]{64}$'", name="checked_digest"),
    CheckConstraint("jsonb_typeof(check_result) = 'object'", name="check_result"),
    CheckConstraint("(checked_digest IS NULL) = (check_result IS NULL)", name="check_pair"),
    _one_of("state", ("open", "checked", "activated", "discarded")),
)

agent_draft_source = Table(
    "agent_draft_source",
    metadata,
    _text("draft_id"),
    _text("project_id"),
    _text("kind"),
    _text("source_id"),
    _text("source_digest"),
    PrimaryKeyConstraint("draft_id", "project_id", "kind", "source_id", "source_digest"),
    _fk("agent_draft", "draft_id"),
    _project_fk(),
    Index(None, "project_id"),
    _one_of("kind", ("learn", "ask", "statistics")),
    CheckConstraint("source_digest ~ '^[0-9a-f]{64}$'", name="source_digest"),
)

agent_proposal = Table(
    "agent_proposal",
    metadata,
    _text("id", primary_key=True),
    _text("project_id", nullable=True),
    _text("role"),
    _text("item"),
    _text("stage_id", nullable=True),
    _json("change"),
    _text("reason"),
    _text("subject_version"),
    _text("fingerprint"),
    _text("state", server_default=text("'open'")),
    _text("reject_code", nullable=True),
    _text("draft_id", nullable=True),
    _int("dismissed_evidence_count", nullable=True),
    _int("revision", server_default=text("1")),
    _time("created_at", now=True),
    _time("updated_at", now=True),
    _project_fk(),
    _fk("agent_draft", "draft_id"),
    Index(None, "draft_id"),
    UniqueConstraint("project_id", "fingerprint"),
    Index(
        "uq_agent_proposal_shared_fingerprint",
        "fingerprint",
        unique=True,
        postgresql_where=text("project_id IS NULL"),
    ),
    CheckConstraint("subject_version ~ '^[0-9a-f]{64}$'", name="subject_version"),
    CheckConstraint("fingerprint ~ '^[0-9a-f]{64}$'", name="fingerprint"),
    CheckConstraint("revision >= 1", name="revision"),
    CheckConstraint("dismissed_evidence_count >= 0", name="dismissed_evidence_count"),
    _one_of("item", ("prompt", "skills", "cli_order", "model_tier", "token_limit", "duration")),
    _one_of("state", ("open", "drafted", "dismissed", "stale", "rejected")),
)

agent_proposal_evidence = Table(
    "agent_proposal_evidence",
    metadata,
    _text("proposal_id"),
    _text("project_id"),
    _text("kind"),
    _text("source_id"),
    _text("source_digest"),
    PrimaryKeyConstraint("proposal_id", "project_id", "kind", "source_id", "source_digest"),
    _fk("agent_proposal", "proposal_id"),
    _project_fk(),
    Index(None, "project_id"),
    _one_of("kind", ("learn", "ask", "statistics")),
    CheckConstraint("source_digest ~ '^[0-9a-f]{64}$'", name="source_digest"),
)

# Chat hết hạn; sổ chi phí không tham chiếu FK ngược về chat.
ask_conversation = Table(
    "ask_conversation",
    metadata,
    _text("id", primary_key=True),
    _text("actor_id"),
    _text("project_id", nullable=True),
    _text("screen"),
    _text("title"),
    _time("created_at", now=True),
    _time("updated_at", now=True),
    _time("expires_at"),
    _actor_fk(),
    _project_fk(),
    Index(None, "project_id"),
    Index(None, "actor_id", "updated_at", "id"),
    Index(None, "expires_at", "id"),
)

ask_question = Table(
    "ask_question",
    metadata,
    _text("id", primary_key=True),
    _text("conversation_id"),
    _int("position"),
    _text("kind"),
    _text("language"),
    _text("text"),
    _text("state"),
    _text("reason", nullable=True),
    _json("answer", nullable=True),
    _count("generation"),
    _text("worker_id", nullable=True),
    _time("lease_expires_at", nullable=True),
    _text("model", nullable=True),
    _text("input_digest", nullable=True),
    _text("reused_from", nullable=True),
    _time("as_of", nullable=True),
    _time("created_at", now=True),
    _time("ended_at", nullable=True),
    ForeignKeyConstraint(("conversation_id",), ("ask_conversation.id",), ondelete="CASCADE"),
    UniqueConstraint("conversation_id", "position"),
    _one_of("kind", ("chat", "report", "explain", "draft", "quick")),
    _one_of("language", ("en", "vi")),
    _one_of("state", ("queued", "running", "done", "failed", "cancelled")),
    CheckConstraint("generation >= 0", name="generation"),
    CheckConstraint(
        "(state = 'running' AND worker_id IS NOT NULL AND lease_expires_at IS NOT NULL) OR "
        "(state <> 'running' AND worker_id IS NULL AND lease_expires_at IS NULL)",
        name="lease",
    ),
    CheckConstraint("(state IN ('done', 'failed', 'cancelled')) = (ended_at IS NOT NULL)", name="ended_at"),
    CheckConstraint("state <> 'failed' OR reason IS NOT NULL", name="reason"),
    CheckConstraint("state <> 'done' OR answer IS NOT NULL", name="answer_required"),
    CheckConstraint(
        "answer IS NULL OR (jsonb_typeof(answer) = 'object' AND "
        "answer ? 'blocks' AND jsonb_typeof(answer->'blocks') = 'array' AND "
        "NOT jsonb_path_exists(answer, '$.blocks[*] ? (@.type() != \"object\")'))",
        name="answer",
    ),
    Index("uq_ask_question_running", "state", unique=True, postgresql_where=text("state = 'running'")),
    Index("ix_ask_question_queued", "created_at", "id", postgresql_where=text("state = 'queued'")),
)

ask_question_project = Table(
    "ask_question_project",
    metadata,
    _text("question_id", primary_key=True),
    _text("project_id", primary_key=True),
    ForeignKeyConstraint(("question_id",), ("ask_question.id",), ondelete="CASCADE"),
    _project_fk(),
    Index(None, "project_id"),
)

ask_source = Table(
    "ask_source",
    metadata,
    _text("question_id"),
    _text("project_id", nullable=True),
    _text("kind"),
    _text("source_id"),
    _text("version", nullable=True),
    _text("digest", nullable=True),
    ForeignKeyConstraint(("question_id",), ("ask_question.id",), ondelete="CASCADE"),
    _project_fk(),
    UniqueConstraint(
        "question_id", "project_id", "kind", "source_id", "version", postgresql_nulls_not_distinct=True
    ),
    Index(None, "project_id"),
)

ask_report = Table(
    "ask_report",
    metadata,
    _text("id", primary_key=True),
    _text("question_id", unique=True),
    _text("kind"),
    _text("project_id", nullable=True),
    Column("period_start", Date, nullable=False),
    Column("period_end", Date, nullable=False),
    _text("request_id", nullable=True),
    ForeignKeyConstraint(("question_id",), ("ask_question.id",), ondelete="CASCADE"),
    _project_fk(),
    _request_fk(),
    _one_of("kind", ("day", "week", "request")),
    CheckConstraint("period_end >= period_start", name="period"),
    CheckConstraint(
        "(kind = 'request') = (request_id IS NOT NULL) AND (request_id IS NULL OR project_id IS NOT NULL)",
        name="request_scope",
    ),
    Index(None, "project_id", "request_id"),
)

ask_report_schedule = Table(
    "ask_report_schedule",
    metadata,
    _text("id", primary_key=True),
    _text("actor_id"),
    _text("project_id", nullable=True),
    _flag("enabled"),
    _int("minute_of_day"),
    _text("timezone"),
    _text("language"),
    _int("revision", server_default=text("1")),
    _actor_fk(),
    _project_fk(),
    UniqueConstraint("actor_id", "project_id", postgresql_nulls_not_distinct=True),
    CheckConstraint("minute_of_day BETWEEN 0 AND 1439", name="minute_of_day"),
    CheckConstraint("revision >= 1", name="revision"),
    _one_of("language", ("en", "vi")),
    Index(None, "project_id"),
)

ask_report_run = Table(
    "ask_report_run",
    metadata,
    _text("schedule_id", primary_key=True),
    Column("period", Date, nullable=False, primary_key=True),
    _text("question_id", nullable=True),
    _fk("ask_report_schedule", "schedule_id"),
    ForeignKeyConstraint(("question_id",), ("ask_question.id",), ondelete="SET NULL"),
    Index(None, "question_id"),
)

ask_call = Table(
    "ask_call",
    metadata,
    _text("id", primary_key=True),
    _text("question_id"),
    _text("actor_id"),
    _int("number"),
    _int("generation"),
    _text("account_id"),
    _text("provider"),
    _text("model"),
    _text("tier"),
    _text("send_state"),
    _time("deadline_at"),
    _time("sent_at", nullable=True),
    _text("status"),
    _big("reserved_tokens"),
    _big("spent_tokens", server_default=text("0")),
    _json("usage", nullable=True),
    _text("provider_call_id", nullable=True),
    _time("pending_since", nullable=True),
    _time("settled_at", nullable=True),
    _time("created_at", now=True),
    _actor_fk(),
    _fk("runtime_account", "account_id"),
    UniqueConstraint("question_id", "number"),
    _one_of("tier", ("cheap", "strong")),
    _one_of("send_state", ("prepared", "sent", "answered", "unknown")),
    _one_of("status", ("held", "pending", "settled")),
    CheckConstraint("number >= 1", name="number"),
    CheckConstraint("generation >= 0", name="generation"),
    CheckConstraint("reserved_tokens > 0", name="reserved_tokens"),
    CheckConstraint("spent_tokens >= 0", name="spent_tokens"),
    CheckConstraint("status <> 'settled' OR settled_at IS NOT NULL", name="settled_at"),
    CheckConstraint("status <> 'pending' OR pending_since IS NOT NULL", name="pending_since"),
    CheckConstraint("(send_state <> 'prepared') = (sent_at IS NOT NULL)", name="sent_at"),
    Index("ix_ask_call_pending_since", "pending_since", postgresql_where=text("status = 'pending'")),
    Index(
        "uq_ask_call_provider_call_id",
        "provider",
        "provider_call_id",
        unique=True,
        postgresql_where=text("provider_call_id IS NOT NULL"),
    ),
    Index(None, "actor_id"),
    Index(None, "account_id"),
)

ask_call_project = Table(
    "ask_call_project",
    metadata,
    _text("call_id", primary_key=True),
    _text("project_id", primary_key=True),
    _fk("ask_call", "call_id"),
    _project_fk(),
    Index(None, "project_id"),
)

ask_call_fund = Table(
    "ask_call_fund",
    metadata,
    _text("call_id", primary_key=True),
    _text("fund_id", primary_key=True),
    _big("held_tokens", server_default=text("0")),
    _big("spent_tokens", server_default=text("0")),
    _fk("ask_call", "call_id"),
    _fk("budget_fund", "fund_id"),
    CheckConstraint("held_tokens >= 0 AND spent_tokens >= 0", name="counters"),
    Index(None, "fund_id"),
)

ask_call_source = Table(
    "ask_call_source",
    metadata,
    _text("call_id"),
    _text("project_id", nullable=True),
    _text("kind"),
    _text("source_id"),
    _text("version", nullable=True),
    _text("digest", nullable=True),
    _fk("ask_call", "call_id"),
    _project_fk(),
    UniqueConstraint(
        "call_id", "project_id", "kind", "source_id", "version", postgresql_nulls_not_distinct=True
    ),
    Index(None, "project_id"),
)

ask_library = Table(
    "ask_library",
    metadata,
    _text("id", primary_key=True),
    _text("kind"),
    _text("project_id", nullable=True),
    _text("source_id"),
    _int("part"),
    _text("version"),
    _text("digest"),
    _text("title"),
    _text("body"),
    _texts("tags"),
    _time("source_at"),
    _time("withdrawn_at", nullable=True),
    _project_fk(),
    _one_of("kind", ("document", "incident", "decision", "agent_change")),
    CheckConstraint("part >= 0", name="part"),
    UniqueConstraint(
        "project_id", "kind", "source_id", "part", "version", postgresql_nulls_not_distinct=True
    ),
)

# K22: bên sử dụng lấy advisory transaction lock 70410022 trước khóa K14.
# Byte jsonb::text chưa nén là chặn trên bảo thủ của JSON chuẩn; ứng dụng đo chuẩn chính xác.
library_release = Table(
    "library_release",
    metadata,
    _text("digest", primary_key=True),
    _text("version", unique=True),
    _json("content"),
    _text("state"),
    _big("revision"),
    _text("created_by"),
    _time("created_at", now=True),
    _text("approved_by", nullable=True),
    _time("approved_at", nullable=True),
    _text("receipt_digest", nullable=True),
    _fk("actor", "created_by", to=("id",)),
    _fk("actor", "approved_by", to=("id",)),
    Index(None, "created_by"),
    Index(None, "approved_by"),
    Index(None, "created_at", "digest"),
    CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="digest"),
    CheckConstraint("receipt_digest ~ '^[0-9a-f]{64}$'", name="receipt_digest"),
    CheckConstraint("revision > 0", name="revision"),
    CheckConstraint("jsonb_typeof(content) = 'object'", name="content"),
    CheckConstraint("octet_length(content::text) <= 8388608", name="content_size"),
    _one_of("state", ("draft", "verified", "approved")),
    CheckConstraint("state = 'draft' OR receipt_digest IS NOT NULL", name="receipt_required"),
    CheckConstraint(
        "(state = 'approved' AND approved_by IS NOT NULL AND approved_at IS NOT NULL) OR "
        "(state <> 'approved' AND approved_by IS NULL AND approved_at IS NULL)",
        name="approval",
    ),
)

# GIN đảo nguồn/parent trên mọi release; UNION trong closure chặn vòng mà không cần bảng cạnh.
library_item = Table(
    "library_item",
    metadata,
    _text("release_digest"),
    _text("item_id"),
    _text("item_digest"),
    _text("kind"),
    _json("source_digests"),
    _json("parent_digests"),
    PrimaryKeyConstraint("release_digest", "item_id"),
    UniqueConstraint("release_digest", "item_id", "item_digest"),
    _fk("library_release", "release_digest", to=("digest",)),
    CheckConstraint("release_digest ~ '^[0-9a-f]{64}$'", name="release_digest"),
    CheckConstraint("item_digest ~ '^[0-9a-f]{64}$'", name="item_digest"),
    _one_of(
        "kind", ("rule", "review", "check", "syntax", "structure", "file_template", "test_template", "case")
    ),
    *(
        CheckConstraint(
            f"jsonb_typeof({column}) = 'array' AND NOT jsonb_path_exists({column}, "
            '\'strict $[*] ? (@.type() != "string" || !(@ like_regex "^[0-9a-f]{64}$"))\')',
            name=column,
        )
        for column in ("source_digests", "parent_digests")
    ),
    Index(
        None, "source_digests", postgresql_using="gin", postgresql_ops={"source_digests": "jsonb_path_ops"}
    ),
    Index(
        None, "parent_digests", postgresql_using="gin", postgresql_ops={"parent_digests": "jsonb_path_ops"}
    ),
)

library_revocation = Table(
    "library_revocation",
    metadata,
    _text("source_digest", primary_key=True),
    _text("reason"),
    _big("revision"),
    _text("actor_id"),
    _time("created_at", now=True),
    _actor_fk(),
    Index(None, "actor_id"),
    CheckConstraint("source_digest ~ '^[0-9a-f]{64}$'", name="source_digest"),
    CheckConstraint("revision > 0", name="revision"),
    _one_of("reason", ("outdated", "rights")),
)

library_use = Table(
    "library_use",
    metadata,
    _text("project_id"),
    _text("attempt_id"),
    _text("release_digest"),
    _text("item_id"),
    _text("item_digest"),
    _time("created_at", now=True),
    PrimaryKeyConstraint("project_id", "attempt_id", "release_digest", "item_id"),
    _fk("attempt", "project_id", "attempt_id"),
    _fk(
        "library_item",
        "release_digest",
        "item_id",
        "item_digest",
        to=("release_digest", "item_id", "item_digest"),
    ),
    Index(None, "release_digest", "item_id", "item_digest"),
    Index(None, "item_digest", "project_id", "attempt_id"),
    CheckConstraint("release_digest ~ '^[0-9a-f]{64}$'", name="release_digest"),
    CheckConstraint("item_digest ~ '^[0-9a-f]{64}$'", name="item_digest"),
)

project_library_binding = Table(
    "project_library_binding",
    metadata,
    _text("project_id", primary_key=True),
    _big("revision"),
    _json("scopes"),
    _text("confirmed_by"),
    _time("confirmed_at"),
    _project_fk(),
    _fk("actor", "confirmed_by", to=("id",)),
    Index(None, "confirmed_by"),
    CheckConstraint("revision > 0", name="revision"),
    CheckConstraint("jsonb_typeof(scopes) = 'array'", name="scopes"),
    CheckConstraint("octet_length(scopes::text) <= 1048576", name="scopes_size"),
)

project_library_scan = Table(
    "project_library_scan",
    metadata,
    _text("project_id", primary_key=True),
    _text("repository_id"),
    _int("repository_epoch"),
    _text("base_sha"),
    _text("library_digest"),
    _json("proposal", nullable=True),
    _time("scanned_at", now=True),
    _text("error_code", nullable=True),
    _time("retry_at", nullable=True),
    _project_fk(),
    CheckConstraint("jsonb_typeof(proposal) = 'object'", name="proposal"),
    CheckConstraint("octet_length(proposal::text) <= 262144", name="proposal_size"),
    CheckConstraint(
        "(proposal IS NOT NULL AND error_code IS NULL AND retry_at IS NULL) OR "
        "(proposal IS NULL AND error_code IS NOT NULL AND retry_at IS NOT NULL)",
        name="result",
    ),
)


github_token_draft = Table(
    "github_token_draft",
    metadata,
    _text("id", primary_key=True),
    _text("project_id", nullable=True),
    _text("profile_ref"),
    Column("profile_revision", Integer, nullable=True),
    _text("repository_url", nullable=True),
    _text("purpose", server_default=text("'save'")),
    Column("can_read", Boolean, nullable=False),
    Column("can_push", Boolean, nullable=False),
    Column("can_open_pr", Boolean, nullable=False),
    Column("ciphertext", LargeBinary, nullable=True),
    _text("key_id", nullable=True),
    _text("worker_id", nullable=True),
    _time("lease_expires_at", nullable=True),
    _text("state", server_default=text("'pending'")),
    _text("result_code", nullable=True),
    _time("created_at", now=True),
    _time("completed_at", nullable=True),
    Column(
        "expires_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now() + interval '10 minutes'"),
    ),
    _int("revision", server_default=text("1")),
    _project_fk(),
    CheckConstraint(
        "(project_id IS NULL) = (purpose IN ('bootstrap_save', 'bootstrap_remove'))", name="project_scope"
    ),
    _one_of("state", ("pending", "checking", "saving", "saved", "failed", "expired", "cancelled")),
    CheckConstraint("revision >= 1", name="revision"),
    CheckConstraint(
        "expires_at > created_at AND expires_at <= created_at + interval '10 minutes'", name="expiry"
    ),
    CheckConstraint("(worker_id IS NULL) = (lease_expires_at IS NULL)", name="lease_pair"),
    CheckConstraint("(ciphertext IS NULL) = (key_id IS NULL)", name="ciphertext_pair"),
    CheckConstraint(
        "(state IN ('saved','failed','expired','cancelled')) = (ciphertext IS NULL)",
        name="ciphertext_cleared",
    ),
    Index(None, "project_id"),
    Index("ix_github_token_draft_due", "state", "expires_at", "lease_expires_at"),
    Index("ix_github_token_draft_profile", "project_id", "profile_ref", "created_at", "id"),
)

Index(
    "uq_github_token_draft_open",
    github_token_draft.c.project_id,
    github_token_draft.c.profile_ref,
    unique=True,
    postgresql_where=text("state IN ('pending','checking','saving')"),
)

Index(
    "uq_github_token_draft_bootstrap_open",
    github_token_draft.c.profile_ref,
    unique=True,
    postgresql_where=text("project_id IS NULL AND state IN ('pending','checking','saving')"),
)

bootstrap_token = Table(
    "bootstrap_token",
    metadata,
    _text("id", primary_key=True, server_default=text("'bootstrap'")),
    Column("stored", Boolean, nullable=False, server_default=text("false")),
    _time("stored_at", nullable=True),
    _time("checked_at", nullable=True),
    _time("last_used_at", nullable=True),
    _text("result_code", nullable=True),
    _json("permissions", nullable=True),
    _int("revision", server_default=text("1")),
    CheckConstraint("id = 'bootstrap'", name="fixed_id"),
    CheckConstraint("revision >= 1", name="revision"),
    CheckConstraint("permissions IS NULL OR jsonb_typeof(permissions) = 'object'", name="permissions_object"),
)

# `reason` rỗng: gói đã được đưa lại danh sách, hàng chỉ giữ revision.
outside_package = Table(
    "outside_package",
    metadata,
    _text("ecosystem"),
    _text("name"),
    _text("reason", nullable=True),
    _big("revision"),
    _text("changed_by"),
    _time("changed_at", now=True),
    PrimaryKeyConstraint("ecosystem", "name"),
    _fk("actor", "changed_by", to=("id",)),
    Index(None, "changed_by"),
    _one_of("ecosystem", ("npm", "pypi", "cargo")),
    CheckConstraint("length(name) BETWEEN 1 AND 200", name="name"),
    CheckConstraint("length(reason) BETWEEN 1 AND 300", name="reason"),
    CheckConstraint("revision > 0", name="revision"),
)

safe_setting = Table(
    "safe_setting",
    metadata,
    _text("key", primary_key=True),
    _json("value"),
    _big("revision"),
    _text("changed_by"),
    _time("changed_at", now=True),
    _one_of(
        "key",
        (
            "timezone",
            "language",
            "dependencies",
            "knowledge",
            "previews",
            "manager_fix",
            "password_login",
            "code_map_prompt",
            "code_map_prompt_tokens",
            "execution",
            "github",
            "merge",
            "bootstrap",
            "first_run",
        ),
    ),
    CheckConstraint("revision > 0", name="revision"),
)


settings_applied = Table(
    "settings_applied",
    metadata,
    _text("service", primary_key=True),
    _big("revision"),
    _time("applied_at", now=True),
    _one_of("service", ("api", "worker", "preview")),
    CheckConstraint("revision >= 0", name="revision"),
)


_ASSIGNMENT_KEYS_PATH = (
    '\'$[*] ? (@.type() == "object").keyvalue() '
    '? (@.key != "account_id" && @.key != "model" && @.key != "effort")\''
)
_ASSIGNMENT_EFFORT_PATH = (
    '\'$[*] ? (exists(@.effort) && (@.effort.type() != "string" || '
    '(@.effort != "low" && @.effort != "medium" && @.effort != "high")))\''
)

assignment = Table(
    "assignment",
    metadata,
    _text("scope"),
    _text("item"),
    _text("level"),
    Column("choices", JSONB, nullable=False),
    _big("revision"),
    _text("changed_by"),
    _time("changed_at", now=True),
    PrimaryKeyConstraint("scope", "item", "level"),
    _one_of("scope", ("role", "stage", "work")),
    _one_of("level", ("normal", "hard", "")),
    CheckConstraint("length(item) > 0", name="item"),
    CheckConstraint(
        f"""jsonb_typeof(choices) = 'array'
        AND jsonb_array_length(choices) BETWEEN 1 AND 20
        AND NOT jsonb_path_exists(choices, '$[*] ? (@.type() != "object"
          || !exists(@.account_id) || !exists(@.model)
          || @.account_id.type() != "string" || @.model.type() != "string"
          || @.account_id == "" || @.model == "")')
        AND NOT jsonb_path_exists(choices, {_ASSIGNMENT_KEYS_PATH})
        AND NOT jsonb_path_exists(choices, {_ASSIGNMENT_EFFORT_PATH})""",
        name="choices",
    ),
    CheckConstraint("revision > 0", name="revision"),
)

automatic_model = Table(
    "automatic_model",
    metadata,
    _text("cli"),
    _text("tier"),
    _text("model"),
    _big("revision"),
    _text("changed_by"),
    _time("changed_at", now=True),
    PrimaryKeyConstraint("cli", "tier"),
    _one_of("cli", ("claude", "codex")),
    _one_of("tier", ("cheap", "strong")),
    CheckConstraint("length(model) > 0", name="model"),
    CheckConstraint("revision > 0", name="revision"),
)

system_status = Table(
    "system_status",
    metadata,
    *_singleton(),
    _json("report"),
    _time("checked_at"),
    _big("revision"),
    CheckConstraint("revision > 0", name="revision"),
)

system_command = Table(
    "system_command",
    metadata,
    _text("id", primary_key=True),
    _text("action"),
    _text("service", nullable=True),
    _text("mode", nullable=True),
    _json("input"),
    _text("idempotency_key", unique=True),
    _text("asked_by"),
    _time("asked_at"),
    _time("started_at", nullable=True),
    _time("ended_at", nullable=True),
    _time("wait_ended_at", nullable=True),
    _text("state"),
    _text("code", nullable=True),
    _json("output", nullable=True),
    _big("revision"),
    _one_of(
        "action",
        (
            "check",
            "restart",
            "stop",
            "start",
            "logs",
            "cleanup_list",
            "cleanup",
            "certify",
            "backup",
            "backup_check",
        ),
    ),
    _one_of("service", ("database", "api", "web", "proxy", "worker", "timer", "preview")),
    _one_of("mode", ("wait", "now")),
    _one_of("state", ("waiting", "running", "done", "failed", "expired")),
    CheckConstraint("revision > 0", name="revision"),
)
Index(
    "ix_system_command_open_service",
    system_command.c.service,
    unique=True,
    postgresql_where=text("action IN ('restart', 'stop', 'start') AND state IN ('waiting', 'running')"),
)


manager_case = Table(
    "manager_case",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _text("stage_run_id"),
    _text("attempt_id"),
    _text("task_id", nullable=True),
    _text("stage_id"),
    _text("error_kind"),
    _text("blocked_reason"),
    _text("original_status"),
    _text("signature"),
    _text("code_digest", nullable=True),
    _text("state", server_default=text("'queued'")),
    _int("revision", server_default=text("1")),
    _text("claim_owner", nullable=True),
    _time("claim_expires_at", nullable=True),
    _json("ticket", nullable=True),
    _text("action", nullable=True),
    _text("repair_run_id", nullable=True),
    _text("outcome", nullable=True),
    _text("stop_reason", nullable=True),
    _text("call_attempt_id", nullable=True),
    _text("usage_id", nullable=True),
    _time("created_at", now=True),
    _time("ended_at", nullable=True),
    PrimaryKeyConstraint("project_id", "id"),
    UniqueConstraint("project_id", "attempt_id"),
    _request_fk(),
    _fk("stage_run", "project_id", "request_id", "repair_run_id"),
    Index(None, "project_id", "request_id", "repair_run_id"),
    _one_of("outcome", ("pending", "resolved", "failed_again")),
    _fk("stage_run", "project_id", "request_id", "stage_run_id"),
    _fk("attempt", "project_id", "stage_run_id", "attempt_id"),
    _fk("task", "project_id", "request_id", "task_id"),
    _fk("attempt", "project_id", "request_id", "call_attempt_id"),
    _fk("usage_record", "project_id", "usage_id"),
    Index(None, "project_id", "request_id", "stage_run_id"),
    Index(None, "project_id", "stage_run_id", "attempt_id"),
    Index(None, "project_id", "request_id", "task_id"),
    Index(None, "project_id", "request_id", "call_attempt_id"),
    Index(None, "project_id", "usage_id"),
    Index(None, "state", "created_at", "project_id", "id"),
    _one_of("error_kind", ErrorKind),
    _one_of("state", ("queued", "asking", "decided", "stopped")),
    _one_of("original_status", ("blocked", "failed")),
    CheckConstraint("revision > 0", name="revision"),
    CheckConstraint("signature ~ '^[0-9a-f]{64}$'", name="signature"),
    CheckConstraint("code_digest ~ '^[0-9a-f]{64}$'", name="code_digest"),
    CheckConstraint("(claim_owner IS NULL) = (claim_expires_at IS NULL)", name="claim"),
    CheckConstraint("(state IN ('decided', 'stopped')) = (ended_at IS NOT NULL)", name="ended"),
    CheckConstraint("state != 'decided' OR (action IS NOT NULL AND ticket IS NOT NULL)", name="decision"),
    CheckConstraint("(state = 'stopped') = (stop_reason IS NOT NULL)", name="stop"),
)

manager_call = Table(
    "manager_call",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("case_id"),
    _text("account_id"),
    _text("model"),
    _text("state", server_default=text("'prepared'")),
    _text("usage_id", nullable=True),
    _time("created_at", now=True),
    PrimaryKeyConstraint("project_id", "id"),
    _fk("manager_case", "project_id", "case_id"),
    _fk("reservation", "project_id", "id"),
    _fk("usage_record", "project_id", "usage_id"),
    Index(None, "project_id", "case_id"),
    Index(None, "project_id", "usage_id"),
    _one_of("state", ("prepared", "sent", "answered", "unknown", "not_sent", "refused")),
)

skill_search = Table(
    "skill_search",
    metadata,
    _text("id", primary_key=True),
    _json("input"),
    _text("state", server_default=text("'queued'")),
    _text("code", nullable=True),
    _json("candidates"),
    _json("ticket", nullable=True),
    _text("account_label", nullable=True),
    _text("model", nullable=True),
    _text("chosen_candidate", nullable=True),
    _text("reading_candidate", nullable=True),
    _text("reading_key", nullable=True),
    _json("deliveries", nullable=True),
    Column(
        "community",
        JSONB,
        nullable=False,
        server_default=text(
            "jsonb_build_object('state', 'idle', 'code', NULL, 'items', jsonb_build_array())"
        ),
    ),
    _text("community_owner", nullable=True),
    _time("community_expires_at", nullable=True),
    _int("community_fence", server_default=text("0")),
    _int("community_attempts", server_default=text("0")),
    _text("claim_owner", nullable=True),
    _time("claim_expires_at", nullable=True),
    _int("claim_count", server_default=text("0")),
    _int("revision", server_default=text("1")),
    _text("created_by"),
    _time("created_at", now=True),
    _time("updated_at", now=True),
    _one_of("state", ("queued", "fetching", "reading", "ready", "failed", "cancelled")),
    CheckConstraint("revision > 0", name="revision"),
    CheckConstraint("claim_count >= 0", name="claim_count"),
    CheckConstraint("(claim_owner IS NULL) = (claim_expires_at IS NULL)", name="claim"),
    Index("ix_skill_search_state_created_at_id", "state", "created_at", "id"),
)

manager_question = Table(
    "manager_question",
    metadata,
    _text("project_id"),
    _text("id"),
    _text("request_id"),
    _text("case_id"),
    _text("task_id", nullable=True),
    _int("revision", server_default=text("1")),
    _int("request_revision"),
    _text("code", nullable=True),
    _json("payload"),
    _time("created_at", now=True),
    _time("closed_at", nullable=True),
    _text("closed_reason", nullable=True),
    _time("answered_at", nullable=True),
    _text("option_id", nullable=True),
    _text("answer_text", nullable=True),
    _text("feedback", nullable=True),
    _text("feedback_run_id", nullable=True),
    _int("remaining_tries", nullable=True),
    PrimaryKeyConstraint("project_id", "id"),
    UniqueConstraint("project_id", "case_id"),
    _request_fk(),
    _fk("manager_case", "project_id", "case_id"),
    _fk("task", "project_id", "request_id", "task_id"),
    _fk("stage_run", "project_id", "request_id", "feedback_run_id"),
    Index(None, "project_id", "request_id", "task_id"),
    Index(None, "project_id", "request_id", "feedback_run_id"),
    Index(
        "uq_manager_question_open",
        "project_id",
        "request_id",
        unique=True,
        postgresql_where=text("closed_at IS NULL"),
    ),
    CheckConstraint("revision > 0", name="revision"),
    CheckConstraint("(closed_at IS NULL) = (closed_reason IS NULL)", name="closed"),
    CheckConstraint(
        "answered_at IS NULL OR (closed_at IS NOT NULL AND feedback IS NOT NULL "
        "AND ((option_id IS NULL) != (answer_text IS NULL)))",
        name="answer",
    ),
    CheckConstraint("remaining_tries BETWEEN 1 AND 5", name="tries"),
)
