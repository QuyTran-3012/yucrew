"""Gói ngoài Library được chủ hệ thống đặt sang bên."""

from alembic import op

revision = "0028_outside_package"
down_revision = "0027_base_refresh"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE outside_package (
      ecosystem TEXT NOT NULL,
      name TEXT NOT NULL,
      reason TEXT,
      revision BIGINT NOT NULL,
      changed_by TEXT NOT NULL,
      changed_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
      CONSTRAINT pk_outside_package PRIMARY KEY (ecosystem, name),
      CONSTRAINT ck_outside_package_ecosystem CHECK (ecosystem IN ('npm', 'pypi', 'cargo')),
      CONSTRAINT ck_outside_package_name CHECK (length(name) BETWEEN 1 AND 200),
      CONSTRAINT ck_outside_package_reason CHECK (length(reason) BETWEEN 1 AND 300),
      CONSTRAINT ck_outside_package_revision CHECK (revision > 0),
      CONSTRAINT fk_outside_package_changed_by FOREIGN KEY (changed_by) REFERENCES actor (id)
    )
    """)
    op.execute("CREATE INDEX ix_outside_package_changed_by ON outside_package (changed_by)")


def downgrade() -> None:
    op.drop_table("outside_package")
