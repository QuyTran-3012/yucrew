"""Gắn hồ sơ Manager với lượt sửa và kết quả kiểm lại."""

from alembic import op

revision = "0037_manager_action"
down_revision = "0036_skill_search"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    ALTER TABLE manager_case ADD COLUMN repair_run_id TEXT;
    ALTER TABLE manager_case ADD COLUMN outcome TEXT;
    ALTER TABLE manager_case ADD CONSTRAINT fk_manager_case_project_id_request_id_repair_run_id
      FOREIGN KEY (project_id, request_id, repair_run_id)
      REFERENCES stage_run (project_id, request_id, id);
    ALTER TABLE manager_case ADD CONSTRAINT ck_manager_case_outcome
      CHECK (outcome IN ('pending', 'resolved', 'failed_again'));
    CREATE INDEX ix_manager_case_project_id_request_id_repair_run_id
      ON manager_case (project_id, request_id, repair_run_id)
    """)


def downgrade() -> None:
    op.execute("""
    DROP INDEX ix_manager_case_project_id_request_id_repair_run_id;
    ALTER TABLE manager_case DROP CONSTRAINT fk_manager_case_project_id_request_id_repair_run_id;
    ALTER TABLE manager_case DROP CONSTRAINT ck_manager_case_outcome;
    ALTER TABLE manager_case DROP COLUMN outcome;
    ALTER TABLE manager_case DROP COLUMN repair_run_id
    """)
