"""Thêm cách đăng nhập cho phiên."""

from alembic import op

revision = "0024_signin_method"
down_revision = "0023_account_parallel"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE runtime_signin_session ADD COLUMN method text NOT NULL DEFAULT 'device'")
    op.execute(
        "ALTER TABLE runtime_signin_session ADD CONSTRAINT ck_runtime_signin_session_method "
        "CHECK ((cli = 'codex' AND method IN ('device','browser')) OR "
        "(cli = 'claude' AND method IN ('device','browser','paste')))"
    )
    op.execute("""
CREATE FUNCTION signin_method_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.method IS DISTINCT FROM OLD.method THEN
    RAISE EXCEPTION 'signin_binding_immutable' USING ERRCODE='23514',
      CONSTRAINT='ck_runtime_signin_session_binding';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER signin_method_binding BEFORE UPDATE ON runtime_signin_session
  FOR EACH ROW EXECUTE FUNCTION signin_method_guard();
""")


def downgrade() -> None:
    op.execute("DROP TRIGGER signin_method_binding ON runtime_signin_session")
    op.execute("DROP FUNCTION signin_method_guard()")
    op.execute("ALTER TABLE runtime_signin_session DROP CONSTRAINT ck_runtime_signin_session_method")
    op.execute("ALTER TABLE runtime_signin_session DROP COLUMN method")
