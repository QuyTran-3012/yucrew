"""Đóng token thuê bao Claude, giữ hàng thu hồi cho lịch sử."""

from alembic import op

revision = "0026_drop_setup_token"
down_revision = "0025_github_token_draft"
branch_labels = None
depends_on = None


def _constraint(legacy: str) -> None:
    op.execute("ALTER TABLE runtime_account DROP CONSTRAINT ck_runtime_account_kind_provider")
    op.execute(
        "ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_kind_provider CHECK ("
        "kind IS NULL OR (provider='anthropic' AND kind IN ('api_key','claude_login')) OR "
        "(provider='anthropic' AND kind='setup_token'" + legacy + ") OR "
        "(provider='openai' AND kind IN ('chatgpt','api_key')))"
    )


def upgrade() -> None:
    op.execute("""
UPDATE runtime_signin_session SET state='cancelled', revision=revision+1,
  pasted_code_ciphertext=NULL, encryption_key_id=NULL, device_code=NULL,
  worker_id=NULL, lease_expires_at=NULL, result_code='signin_required'
WHERE state IN ('starting','waiting','checking') AND
  ((cli='claude' AND method='device') OR account_id IN
    (SELECT id FROM runtime_account WHERE kind='setup_token') OR target_account_id IN
    (SELECT id FROM runtime_account WHERE kind='setup_token'));
UPDATE runtime_account_save_intent SET state='failed', result_code='signin_required',
  completed_at=now(), worker_id=NULL, lease_expires_at=NULL
WHERE state IN ('intended','file_written') AND draft_id IN
  (SELECT id FROM runtime_account_draft WHERE form->>'kind'='setup_token');
UPDATE runtime_account_draft SET state='failed', revision=revision+1,
  credential_ciphertext=NULL, encryption_key_id=NULL, worker_id=NULL,
  lease_expires_at=NULL, result_code='signin_required'
WHERE form->>'kind'='setup_token' AND state IN ('pending','checking','checked','saving');
UPDATE runtime_account_draft SET credential_ciphertext=NULL, encryption_key_id=NULL
WHERE form->>'kind'='setup_token';
UPDATE runtime_account SET kind='setup_token'
WHERE provider='anthropic' AND id IN (
  SELECT i.target_account_id FROM runtime_account_save_intent i
  JOIN runtime_account_draft d ON d.id=i.draft_id
  WHERE d.form->>'kind'='setup_token' AND i.state='failed' AND i.result_code='signin_required');
INSERT INTO audit_log(action,detail)
  SELECT 'account.revoke',jsonb_build_object('account',id)
  FROM runtime_account WHERE kind='setup_token' AND status<>'revoked';
UPDATE runtime_account SET status='revoked', enabled=false, revoked_at=now(),
  epoch=epoch+1, revision=revision+1, needs_signin_at=now(), needs_signin_code='signin_required'
WHERE kind='setup_token' AND status<>'revoked';
""")
    _constraint(" AND status='revoked'")
    op.execute("ALTER TABLE runtime_signin_session ALTER COLUMN method DROP DEFAULT")


def downgrade() -> None:
    op.execute("""
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM runtime_account WHERE kind='setup_token') THEN
    RAISE EXCEPTION 'setup_token_accounts_exist';
  END IF;
END $$
""")
    op.execute("ALTER TABLE runtime_signin_session ALTER COLUMN method SET DEFAULT 'device'")
    _constraint("")
