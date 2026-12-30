"""core schema"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_core"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "actor",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("kind IN ('owner', 'manager', 'worker')", name=op.f("ck_actor_kind")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_actor")),
    )
    op.create_table(
        "login_throttle",
        sa.Column("singleton", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("failures", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("blocked_until", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("singleton", name=op.f("ck_login_throttle_singleton")),
        sa.PrimaryKeyConstraint("singleton", name=op.f("pk_login_throttle")),
    )
    op.create_table(
        "project",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("config_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_project")),
    )
    op.create_table(
        "service_state",
        sa.Column("singleton", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("paused", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("pause_reason", sa.Text(), nullable=True),
        sa.CheckConstraint("singleton", name=op.f("ck_service_state_singleton")),
        sa.PrimaryKeyConstraint("singleton", name=op.f("pk_service_state")),
    )
    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=True),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("detail", postgresql.JSONB(none_as_null=True), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["actor.id"], name=op.f("fk_audit_log_actor_id")),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], name=op.f("fk_audit_log_project_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_log")),
    )
    op.create_index(op.f("ix_audit_log_actor_id"), "audit_log", ["actor_id"], unique=False)
    op.create_index(op.f("ix_audit_log_project_id"), "audit_log", ["project_id"], unique=False)
    op.create_table(
        "event",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("stream_seq", sa.BigInteger(), nullable=False),
        sa.Column("schema_version", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(none_as_null=True), nullable=False),
        sa.Column("attempt_id", sa.Text(), nullable=True),
        sa.Column("generation", sa.Integer(), nullable=True),
        sa.Column("policy_epoch", sa.Integer(), nullable=True),
        sa.Column("actor_id", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "(attempt_id IS NULL) = (generation IS NULL)", name=op.f("ck_event_attempt_generation")
        ),
        sa.CheckConstraint("stream_seq >= 1", name=op.f("ck_event_stream_seq")),
        sa.ForeignKeyConstraint(["actor_id"], ["actor.id"], name=op.f("fk_event_actor_id")),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], name=op.f("fk_event_project_id")),
        sa.PrimaryKeyConstraint("project_id", "stream_seq", name=op.f("pk_event")),
    )
    op.create_index(op.f("ix_event_actor_id"), "event", ["actor_id"], unique=False)
    op.create_table(
        "idempotency_record",
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("operation", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("response", postgresql.JSONB(none_as_null=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["actor.id"], name=op.f("fk_idempotency_record_actor_id")),
        sa.ForeignKeyConstraint(
            ["project_id"], ["project.id"], name=op.f("fk_idempotency_record_project_id")
        ),
        sa.PrimaryKeyConstraint(
            "actor_id", "project_id", "operation", "key", name=op.f("pk_idempotency_record")
        ),
    )
    op.create_index(
        op.f("ix_idempotency_record_project_id"), "idempotency_record", ["project_id"], unique=False
    )
    op.create_table(
        "outbox",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("topic", sa.Text(), nullable=False),
        sa.Column("dedupe_key", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(none_as_null=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("done_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("tries", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], name=op.f("fk_outbox_project_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_outbox")),
        sa.UniqueConstraint("project_id", "dedupe_key", name=op.f("uq_outbox_project_id_dedupe_key")),
    )
    op.create_index(
        "ix_outbox_pending",
        "outbox",
        ["id"],
        unique=False,
        postgresql_where=sa.text("done_at IS NULL AND failed_at IS NULL"),
    )
    op.create_table(
        "owner_credential",
        sa.Column("singleton", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("recovery_hash", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("singleton", name=op.f("ck_owner_credential_singleton")),
        sa.ForeignKeyConstraint(["actor_id"], ["actor.id"], name=op.f("fk_owner_credential_actor_id")),
        sa.PrimaryKeyConstraint("singleton", name=op.f("pk_owner_credential")),
    )
    op.create_index(op.f("ix_owner_credential_actor_id"), "owner_credential", ["actor_id"], unique=False)
    op.create_table(
        "project_member",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["actor.id"], name=op.f("fk_project_member_actor_id")),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], name=op.f("fk_project_member_project_id")),
        sa.PrimaryKeyConstraint("project_id", "actor_id", name=op.f("pk_project_member")),
    )
    op.create_index(op.f("ix_project_member_actor_id"), "project_member", ["actor_id"], unique=False)
    op.create_table(
        "repository_profile",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("ref", sa.Text(), nullable=False),
        sa.Column("can_read", sa.Boolean(), nullable=True),
        sa.Column("can_push", sa.Boolean(), nullable=True),
        sa.Column("can_open_pr", sa.Boolean(), nullable=True),
        sa.ForeignKeyConstraint(
            ["project_id"], ["project.id"], name=op.f("fk_repository_profile_project_id")
        ),
        sa.PrimaryKeyConstraint("project_id", "ref", name=op.f("pk_repository_profile")),
    )
    op.create_table(
        "request",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("workflow", sa.Text(), nullable=False),
        sa.Column("touches_ui", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("touches_backend", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("has_approved_baseline", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("draft", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("previous_status", sa.Text(), nullable=True),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("cursor", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("current_stage_id", sa.Text(), nullable=True),
        sa.Column("base_sha", sa.Text(), nullable=True),
        sa.Column("head_sha", sa.Text(), nullable=True),
        sa.Column("design_feedback", sa.Text(), nullable=True),
        sa.Column("merge", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "previous_status IN ('planning', 'waiting_approval', 'running', 'pr_open', "
            "'merged', 'paused', 'blocked', 'failed', 'cancelled')",
            name=op.f("ck_request_previous_status"),
        ),
        sa.CheckConstraint(
            "status IN ('planning', 'waiting_approval', 'running', 'pr_open', 'merged', "
            "'paused', 'blocked', 'failed', 'cancelled')",
            name=op.f("ck_request_status"),
        ),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_request_revision")),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], name=op.f("fk_request_project_id")),
        sa.PrimaryKeyConstraint("project_id", "id", name=op.f("pk_request")),
        sa.UniqueConstraint("project_id", "key", name=op.f("uq_request_project_id_key")),
    )
    op.create_index(
        "ix_request_keyset",
        "request",
        ["project_id", sa.literal_column("created_at DESC"), sa.literal_column("id DESC")],
        unique=False,
    )
    op.create_table(
        "session",
        sa.Column("token_sha256", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column(
            "last_seen_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["actor_id"], ["actor.id"], name=op.f("fk_session_actor_id")),
        sa.PrimaryKeyConstraint("token_sha256", name=op.f("pk_session")),
    )
    op.create_index(op.f("ix_session_actor_id"), "session", ["actor_id"], unique=False)
    op.create_table(
        "stream_counter",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("last_seq", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.CheckConstraint("last_seq >= 0", name=op.f("ck_stream_counter_last_seq")),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], name=op.f("fk_stream_counter_project_id")),
        sa.PrimaryKeyConstraint("project_id", name=op.f("pk_stream_counter")),
    )
    op.create_table(
        "design_revision",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column(
            "artifact_ids", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False
        ),
        sa.Column("feedback", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_design_revision_revision")),
        sa.ForeignKeyConstraint(
            ["project_id", "request_id"],
            ["request.project_id", "request.id"],
            name=op.f("fk_design_revision_project_id_request_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "request_id", "revision", name=op.f("pk_design_revision")),
    )
    op.create_table(
        "manager_decision",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("source", sa.Text(), server_default=sa.text("'policy'"), nullable=False),
        sa.Column("cause", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("remaining_retries", sa.Integer(), nullable=False),
        sa.CheckConstraint("source IN ('policy')", name=op.f("ck_manager_decision_source")),
        sa.CheckConstraint("remaining_retries >= 0", name=op.f("ck_manager_decision_remaining_retries")),
        sa.ForeignKeyConstraint(
            ["project_id", "request_id"],
            ["request.project_id", "request.id"],
            name=op.f("fk_manager_decision_project_id_request_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "id", name=op.f("pk_manager_decision")),
    )
    op.create_index(
        op.f("ix_manager_decision_project_id_request_id"),
        "manager_decision",
        ["project_id", "request_id"],
        unique=False,
    )
    op.create_table(
        "pr_check",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("head_sha", sa.Text(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "request_id"],
            ["request.project_id", "request.id"],
            name=op.f("fk_pr_check_project_id_request_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "id", name=op.f("pk_pr_check")),
    )
    op.create_index(
        op.f("ix_pr_check_project_id_request_id"), "pr_check", ["project_id", "request_id"], unique=False
    )
    op.create_table(
        "repository_binding",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("github_repo_id", sa.BigInteger(), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("identity", sa.Text(), nullable=False),
        sa.Column("default_branch", sa.Text(), nullable=False),
        sa.Column("profile_ref", sa.Text(), nullable=False),
        sa.Column("permissions", postgresql.JSONB(none_as_null=True), nullable=False),
        sa.Column("permission_revision", sa.Integer(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("remote_sha", sa.Text(), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("check_source", sa.Text(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("clone_path", sa.Text(), nullable=True),
        sa.Column("context_stale", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("graphify_stale", sa.Boolean(), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('registered', 'checking', 'permission_denied', 'cloning', "
            "'clone_failed', 'ready', 'syncing', 'sync_failed', 'disabled', 'archived')",
            name=op.f("ck_repository_binding_status"),
        ),
        sa.CheckConstraint(
            "revision >= 1 AND permission_revision >= 1 AND epoch >= 0",
            name=op.f("ck_repository_binding_counters"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "profile_ref"],
            ["repository_profile.project_id", "repository_profile.ref"],
            name=op.f("fk_repository_binding_project_id_profile_ref"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["project.id"], name=op.f("fk_repository_binding_project_id")
        ),
        sa.PrimaryKeyConstraint("project_id", "id", name=op.f("pk_repository_binding")),
    )
    op.create_index(
        op.f("ix_repository_binding_project_id_profile_ref"),
        "repository_binding",
        ["project_id", "profile_ref"],
        unique=False,
    )
    op.create_index(
        "uq_repository_binding_github",
        "repository_binding",
        ["github_repo_id"],
        unique=True,
        postgresql_where=sa.text("archived_at IS NULL AND github_repo_id IS NOT NULL"),
    )
    op.create_index(
        "uq_repository_binding_identity",
        "repository_binding",
        ["identity"],
        unique=True,
        postgresql_where=sa.text("archived_at IS NULL"),
    )
    op.create_index(
        "uq_repository_binding_project",
        "repository_binding",
        ["project_id"],
        unique=True,
        postgresql_where=sa.text("archived_at IS NULL"),
    )
    op.create_table(
        "request_diff",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("head_sha", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("files", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "request_id"],
            ["request.project_id", "request.id"],
            name=op.f("fk_request_diff_project_id_request_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "id", name=op.f("pk_request_diff")),
    )
    op.create_index(
        op.f("ix_request_diff_project_id_request_id"),
        "request_diff",
        ["project_id", "request_id"],
        unique=False,
    )
    op.create_table(
        "system_record",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("producer", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(none_as_null=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('approval', 'merge_receipt', 'checkpoint')", name=op.f("ck_system_record_kind")
        ),
        sa.CheckConstraint("producer IN ('api', 'worker')", name=op.f("ck_system_record_producer")),
        sa.ForeignKeyConstraint(
            ["project_id", "request_id"],
            ["request.project_id", "request.id"],
            name=op.f("fk_system_record_project_id_request_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "id", name=op.f("pk_system_record")),
    )
    op.create_index(
        op.f("ix_system_record_project_id_request_id"),
        "system_record",
        ["project_id", "request_id"],
        unique=False,
    )
    op.create_table(
        "task",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("token_estimate", sa.BigInteger(), nullable=False),
        sa.Column("retry_kind", sa.Text(), server_default=sa.text("'temporary'"), nullable=False),
        sa.Column("retry_temporary", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("retry_fix", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("retry_scope", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("reconciled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("reserved_tokens", sa.BigInteger(), nullable=True),
        sa.Column("pending_tokens", sa.BigInteger(), nullable=True),
        sa.CheckConstraint("retry_kind IN ('temporary', 'fix', 'scope')", name=op.f("ck_task_retry_kind")),
        sa.CheckConstraint(
            "status IN ('planned', 'queued', 'running', 'completed', 'paused', 'blocked', "
            "'failed', 'cancelled')",
            name=op.f("ck_task_status"),
        ),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_task_revision")),
        sa.ForeignKeyConstraint(
            ["project_id", "request_id"],
            ["request.project_id", "request.id"],
            name=op.f("fk_task_project_id_request_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "id", name=op.f("pk_task")),
        sa.UniqueConstraint("project_id", "key", name=op.f("uq_task_project_id_key")),
        sa.UniqueConstraint("project_id", "request_id", "id", name=op.f("uq_task_project_id_request_id_id")),
    )
    op.create_table(
        "repository_operation",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("repository_id", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("trace_id", sa.Text(), nullable=True),
        sa.Column("previous_status", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_eligible", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.CheckConstraint(
            "action IN ('check-access', 'clone', 'sync', 'disable', 'enable', 'archive')",
            name=op.f("ck_repository_operation_action"),
        ),
        sa.CheckConstraint(
            "previous_status IN ('registered', 'checking', 'permission_denied', 'cloning', "
            "'clone_failed', 'ready', 'syncing', 'sync_failed', 'disabled', 'archived')",
            name=op.f("ck_repository_operation_previous_status"),
        ),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'unknown')",
            name=op.f("ck_repository_operation_status"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "repository_id"],
            ["repository_binding.project_id", "repository_binding.id"],
            name=op.f("fk_repository_operation_project_id_repository_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "id", name=op.f("pk_repository_operation")),
    )
    op.create_index(
        op.f("ix_repository_operation_project_id_repository_id"),
        "repository_operation",
        ["project_id", "repository_id"],
        unique=False,
    )
    op.create_index(
        "uq_repository_operation_running",
        "repository_operation",
        ["project_id", "repository_id"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_table(
        "stage_run",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("task_id", sa.Text(), nullable=True),
        sa.Column("stage_id", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.CheckConstraint("(scope = 'task') = (task_id IS NOT NULL)", name=op.f("ck_stage_run_scope_task")),
        sa.CheckConstraint("scope IN ('task', 'request')", name=op.f("ck_stage_run_scope")),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'waiting_approval', 'succeeded', 'failed', "
            "'skipped', 'cancelled')",
            name=op.f("ck_stage_run_status"),
        ),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_stage_run_revision")),
        sa.ForeignKeyConstraint(
            ["project_id", "request_id", "task_id"],
            ["task.project_id", "task.request_id", "task.id"],
            name=op.f("fk_stage_run_project_id_request_id_task_id"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "request_id"],
            ["request.project_id", "request.id"],
            name=op.f("fk_stage_run_project_id_request_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "id", name=op.f("pk_stage_run")),
        sa.UniqueConstraint(
            "project_id", "request_id", "id", name=op.f("uq_stage_run_project_id_request_id_id")
        ),
    )
    op.create_index(
        op.f("ix_stage_run_project_id_request_id_task_id"),
        "stage_run",
        ["project_id", "request_id", "task_id"],
        unique=False,
    )
    op.create_table(
        "attempt",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("stage_run_id", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("policy_epoch", sa.Integer(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cli", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("error_kind", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("budget", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("commands", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column(
            "input_artifact_ids", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False
        ),
        sa.Column(
            "output_artifact_ids", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False
        ),
        sa.Column("reserved_tokens", sa.BigInteger(), nullable=True),
        sa.Column("pending_tokens", sa.BigInteger(), nullable=True),
        sa.Column("checkpoint_id", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "error_kind IN ('quota', 'auth', 'timeout', 'crash', 'test_fail', 'budget', "
            "'artifact_invalid', 'sandbox_violation', 'scope_violation', 'review_changes', "
            "'design_check_fail', 'qa_fail', 'design_drift', 'preview_unavailable', "
            "'security_blocked', 'stale_revision', 'reconciliation_required')",
            name=op.f("ck_attempt_error_kind"),
        ),
        sa.CheckConstraint("generation >= 0 AND policy_epoch >= 0", name=op.f("ck_attempt_counters")),
        sa.ForeignKeyConstraint(
            ["project_id", "checkpoint_id"],
            ["system_record.project_id", "system_record.id"],
            name=op.f("fk_attempt_project_id_checkpoint_id"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "stage_run_id"],
            ["stage_run.project_id", "stage_run.id"],
            name=op.f("fk_attempt_project_id_stage_run_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "id", name=op.f("pk_attempt")),
        sa.UniqueConstraint(
            "project_id", "stage_run_id", "id", name=op.f("uq_attempt_project_id_stage_run_id_id")
        ),
    )
    op.create_index(
        op.f("ix_attempt_project_id_checkpoint_id"), "attempt", ["project_id", "checkpoint_id"], unique=False
    )
    op.create_table(
        "gate",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("gate_run_id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("target_revision", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("blockers", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_reason", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "closed_reason IN ('request_cancelled', 'pr_closed', 'superseded')",
            name=op.f("ck_gate_closed_reason"),
        ),
        sa.CheckConstraint("kind IN ('plan', 'design', 'pr')", name=op.f("ck_gate_kind")),
        sa.CheckConstraint("revision >= 1 AND target_revision >= 1", name=op.f("ck_gate_revision")),
        sa.ForeignKeyConstraint(
            ["project_id", "request_id", "gate_run_id"],
            ["stage_run.project_id", "stage_run.request_id", "stage_run.id"],
            name=op.f("fk_gate_project_id_request_id_gate_run_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "gate_run_id", name=op.f("pk_gate")),
        sa.UniqueConstraint(
            "project_id", "gate_run_id", "kind", name=op.f("uq_gate_project_id_gate_run_id_kind")
        ),
    )
    op.create_index(
        op.f("ix_gate_project_id_request_id_gate_run_id"),
        "gate",
        ["project_id", "request_id", "gate_run_id"],
        unique=False,
    )
    op.create_table(
        "approval",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("gate_run_id", sa.Text(), nullable=False),
        sa.Column("gate", sa.Text(), nullable=False),
        sa.Column("target_id", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("repo", sa.Text(), nullable=True),
        sa.Column("pr_number", sa.Integer(), nullable=True),
        sa.Column("target_branch", sa.Text(), nullable=True),
        sa.Column("base_sha", sa.Text(), nullable=True),
        sa.Column("head_sha", sa.Text(), nullable=True),
        sa.Column("evidence_digest", sa.Text(), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.CheckConstraint("decision IN ('approved', 'rejected')", name=op.f("ck_approval_decision")),
        sa.CheckConstraint("gate IN ('plan', 'design', 'pr')", name=op.f("ck_approval_gate")),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_approval_revision")),
        sa.ForeignKeyConstraint(["actor_id"], ["actor.id"], name=op.f("fk_approval_actor_id")),
        sa.ForeignKeyConstraint(
            ["project_id", "gate_run_id", "gate"],
            ["gate.project_id", "gate.gate_run_id", "gate.kind"],
            name=op.f("fk_approval_project_id_gate_run_id_gate"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "request_id", "gate_run_id"],
            ["stage_run.project_id", "stage_run.request_id", "stage_run.id"],
            name=op.f("fk_approval_project_id_request_id_gate_run_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "id", name=op.f("pk_approval")),
        sa.UniqueConstraint("project_id", "gate_run_id", name=op.f("uq_approval_project_id_gate_run_id")),
    )
    op.create_index(op.f("ix_approval_actor_id"), "approval", ["actor_id"], unique=False)
    op.create_index(
        op.f("ix_approval_project_id_gate_run_id_gate"),
        "approval",
        ["project_id", "gate_run_id", "gate"],
        unique=False,
    )
    op.create_index(
        op.f("ix_approval_project_id_request_id_gate_run_id"),
        "approval",
        ["project_id", "request_id", "gate_run_id"],
        unique=False,
    )
    op.create_table(
        "artifact",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("task_id", sa.Text(), nullable=True),
        sa.Column("stage_run_id", sa.Text(), nullable=False),
        sa.Column("attempt_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("base_sha", sa.Text(), nullable=False),
        sa.Column("head_sha", sa.Text(), nullable=True),
        sa.Column("snapshot_id", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("blob_sha256", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("media_type", sa.Text(), nullable=False),
        sa.Column("content", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("producer", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("retain_until", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("(scope = 'task') = (task_id IS NOT NULL)", name=op.f("ck_artifact_scope_task")),
        sa.CheckConstraint(
            "content IS NULL OR kind NOT IN ('design_spec', 'diff', 'patch', 'plan_md', "
            "'requirements', 'screenshots')",
            name=op.f("ck_artifact_content_kind"),
        ),
        sa.CheckConstraint("scope IN ('task', 'request')", name=op.f("ck_artifact_scope")),
        sa.CheckConstraint("size_bytes >= 0", name=op.f("ck_artifact_size_bytes")),
        sa.ForeignKeyConstraint(
            ["project_id", "request_id", "stage_run_id"],
            ["stage_run.project_id", "stage_run.request_id", "stage_run.id"],
            name=op.f("fk_artifact_project_id_request_id_stage_run_id"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "request_id", "task_id"],
            ["task.project_id", "task.request_id", "task.id"],
            name=op.f("fk_artifact_project_id_request_id_task_id"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "request_id"],
            ["request.project_id", "request.id"],
            name=op.f("fk_artifact_project_id_request_id"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "stage_run_id", "attempt_id"],
            ["attempt.project_id", "attempt.stage_run_id", "attempt.id"],
            name=op.f("fk_artifact_project_id_stage_run_id_attempt_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "id", name=op.f("pk_artifact")),
    )
    op.create_index(
        op.f("ix_artifact_project_id_request_id_stage_run_id"),
        "artifact",
        ["project_id", "request_id", "stage_run_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_artifact_project_id_request_id_task_id"),
        "artifact",
        ["project_id", "request_id", "task_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_artifact_project_id_stage_run_id_attempt_id"),
        "artifact",
        ["project_id", "stage_run_id", "attempt_id"],
        unique=False,
    )
    op.create_table(
        "usage_record",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("attempt_id", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("source_namespace", sa.Text(), nullable=True),
        sa.Column("provider_call_id", sa.Text(), nullable=True),
        sa.Column("payload", postgresql.JSONB(none_as_null=True), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "attempt_id"],
            ["attempt.project_id", "attempt.id"],
            name=op.f("fk_usage_record_project_id_attempt_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "id", name=op.f("pk_usage_record")),
        sa.UniqueConstraint(
            "provider",
            "source_namespace",
            "provider_call_id",
            name=op.f("uq_usage_record_provider_source_namespace_provider_call_id"),
        ),
    )
    op.create_index(
        op.f("ix_usage_record_project_id_attempt_id"),
        "usage_record",
        ["project_id", "attempt_id"],
        unique=False,
    )
    op.create_table(
        "approval_carryover",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("approval_id", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("payload", postgresql.JSONB(none_as_null=True), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "approval_id"],
            ["approval.project_id", "approval.id"],
            name=op.f("fk_approval_carryover_project_id_approval_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "id", name=op.f("pk_approval_carryover")),
    )
    op.create_index(
        op.f("ix_approval_carryover_project_id_approval_id"),
        "approval_carryover",
        ["project_id", "approval_id"],
        unique=False,
    )
    op.create_table(
        "plan",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(none_as_null=True), nullable=False),
        sa.Column("artifact_id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("version >= 1", name=op.f("ck_plan_version")),
        sa.ForeignKeyConstraint(
            ["project_id", "artifact_id"],
            ["artifact.project_id", "artifact.id"],
            name=op.f("fk_plan_project_id_artifact_id"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "request_id"],
            ["request.project_id", "request.id"],
            name=op.f("fk_plan_project_id_request_id"),
        ),
        sa.PrimaryKeyConstraint("project_id", "request_id", "version", name=op.f("pk_plan")),
    )
    op.create_index(
        op.f("ix_plan_project_id_artifact_id"), "plan", ["project_id", "artifact_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_plan_project_id_artifact_id"), table_name="plan")
    op.drop_table("plan")
    op.drop_index(op.f("ix_approval_carryover_project_id_approval_id"), table_name="approval_carryover")
    op.drop_table("approval_carryover")
    op.drop_index(op.f("ix_usage_record_project_id_attempt_id"), table_name="usage_record")
    op.drop_table("usage_record")
    op.drop_index(op.f("ix_artifact_project_id_stage_run_id_attempt_id"), table_name="artifact")
    op.drop_index(op.f("ix_artifact_project_id_request_id_task_id"), table_name="artifact")
    op.drop_index(op.f("ix_artifact_project_id_request_id_stage_run_id"), table_name="artifact")
    op.drop_table("artifact")
    op.drop_index(op.f("ix_approval_project_id_request_id_gate_run_id"), table_name="approval")
    op.drop_index(op.f("ix_approval_project_id_gate_run_id_gate"), table_name="approval")
    op.drop_index(op.f("ix_approval_actor_id"), table_name="approval")
    op.drop_table("approval")
    op.drop_index(op.f("ix_gate_project_id_request_id_gate_run_id"), table_name="gate")
    op.drop_table("gate")
    op.drop_index(op.f("ix_attempt_project_id_checkpoint_id"), table_name="attempt")
    op.drop_table("attempt")
    op.drop_index(op.f("ix_stage_run_project_id_request_id_task_id"), table_name="stage_run")
    op.drop_table("stage_run")
    op.drop_index(
        "uq_repository_operation_running",
        table_name="repository_operation",
        postgresql_where=sa.text("status = 'running'"),
    )
    op.drop_index(op.f("ix_repository_operation_project_id_repository_id"), table_name="repository_operation")
    op.drop_table("repository_operation")
    op.drop_table("task")
    op.drop_index(op.f("ix_system_record_project_id_request_id"), table_name="system_record")
    op.drop_table("system_record")
    op.drop_index(op.f("ix_request_diff_project_id_request_id"), table_name="request_diff")
    op.drop_table("request_diff")
    op.drop_index(
        "uq_repository_binding_project",
        table_name="repository_binding",
        postgresql_where=sa.text("archived_at IS NULL"),
    )
    op.drop_index(
        "uq_repository_binding_identity",
        table_name="repository_binding",
        postgresql_where=sa.text("archived_at IS NULL"),
    )
    op.drop_index(
        "uq_repository_binding_github",
        table_name="repository_binding",
        postgresql_where=sa.text("archived_at IS NULL AND github_repo_id IS NOT NULL"),
    )
    op.drop_index(op.f("ix_repository_binding_project_id_profile_ref"), table_name="repository_binding")
    op.drop_table("repository_binding")
    op.drop_index(op.f("ix_pr_check_project_id_request_id"), table_name="pr_check")
    op.drop_table("pr_check")
    op.drop_index(op.f("ix_manager_decision_project_id_request_id"), table_name="manager_decision")
    op.drop_table("manager_decision")
    op.drop_table("design_revision")
    op.drop_table("stream_counter")
    op.drop_index(op.f("ix_session_actor_id"), table_name="session")
    op.drop_table("session")
    op.drop_index("ix_request_keyset", table_name="request")
    op.drop_table("request")
    op.drop_table("repository_profile")
    op.drop_index(op.f("ix_project_member_actor_id"), table_name="project_member")
    op.drop_table("project_member")
    op.drop_index(op.f("ix_owner_credential_actor_id"), table_name="owner_credential")
    op.drop_table("owner_credential")
    op.drop_index(
        "ix_outbox_pending",
        table_name="outbox",
        postgresql_where=sa.text("done_at IS NULL AND failed_at IS NULL"),
    )
    op.drop_table("outbox")
    op.drop_index(op.f("ix_idempotency_record_project_id"), table_name="idempotency_record")
    op.drop_table("idempotency_record")
    op.drop_index(op.f("ix_event_actor_id"), table_name="event")
    op.drop_table("event")
    op.drop_index(op.f("ix_audit_log_project_id"), table_name="audit_log")
    op.drop_index(op.f("ix_audit_log_actor_id"), table_name="audit_log")
    op.drop_table("audit_log")
    op.drop_table("service_state")
    op.drop_table("project")
    op.drop_table("login_throttle")
    op.drop_table("actor")
