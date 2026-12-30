"""Bỏ model trên tài khoản; giữ quyền bật trong danh sách model."""

from alembic import op

revision = "0032_drop_account_models"
down_revision = "0031_assignments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    ALTER TABLE runtime_account DROP CONSTRAINT ck_runtime_account_model_names,
      DROP COLUMN cheap_model, DROP COLUMN strong_model;
    ALTER TABLE runtime_account_draft DROP CONSTRAINT ck_runtime_account_draft_form;
    ALTER TABLE runtime_account_draft DISABLE TRIGGER runtime_account_draft_forward;
    UPDATE runtime_account_draft SET form = (form - 'cheap_model' - 'strong_model') ||
      jsonb_build_object('models', (SELECT coalesce(jsonb_agg(model), '[]'::jsonb)
        FROM (SELECT DISTINCT model FROM (VALUES (form->>'cheap_model'),
          (form->>'strong_model')) names(model) WHERE model IS NOT NULL) names));
    ALTER TABLE runtime_account_draft ENABLE TRIGGER runtime_account_draft_forward;
    ALTER TABLE runtime_account_draft ADD CONSTRAINT ck_runtime_account_draft_form CHECK (
      jsonb_typeof(form) = 'object' AND form -
      ARRAY['provider','kind','label','custom_origin','api_path','auth_style','models']::text[]
        = '{}'::jsonb);
    """)


def downgrade() -> None:
    op.execute("""
    ALTER TABLE runtime_account ADD COLUMN cheap_model TEXT, ADD COLUMN strong_model TEXT,
      ADD CONSTRAINT ck_runtime_account_model_names CHECK (
        (cheap_model IS NULL OR length(cheap_model) > 0) AND
        (strong_model IS NULL OR length(strong_model) > 0));
    ALTER TABLE runtime_account_draft DROP CONSTRAINT ck_runtime_account_draft_form;
    ALTER TABLE runtime_account_draft DISABLE TRIGGER runtime_account_draft_forward;
    UPDATE runtime_account_draft SET form = (form - 'models') ||
      jsonb_build_object('cheap_model', null, 'strong_model', null);
    ALTER TABLE runtime_account_draft ENABLE TRIGGER runtime_account_draft_forward;
    ALTER TABLE runtime_account_draft ADD CONSTRAINT ck_runtime_account_draft_form CHECK (
      jsonb_typeof(form) = 'object' AND form -
      ARRAY['provider','kind','label','custom_origin','api_path','auth_style',
        'cheap_model','strong_model']::text[] = '{}'::jsonb);
    """)
