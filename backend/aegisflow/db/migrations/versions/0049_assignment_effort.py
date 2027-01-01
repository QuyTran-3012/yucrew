"""Allow an optional reasoning effort on assignment choices."""

from alembic import op

revision = "0049_assignment_effort"
down_revision = "0048_first_run"
branch_labels = None
depends_on = None

_OLD_KEY_PATH = '\'$[*] ? (@.type() == "object").keyvalue() ? (@.key != "account_id" && @.key != "model")\''
_NEW_KEY_PATH = (
    '\'$[*] ? (@.type() == "object").keyvalue() '
    '? (@.key != "account_id" && @.key != "model" && @.key != "effort")\''
)
_EFFORT_PATH = (
    '\'$[*] ? (exists(@.effort) && (@.effort.type() != "string" || '
    '(@.effort != "low" && @.effort != "medium" && @.effort != "high")))\''
)

_OLD = f"""jsonb_typeof(choices) = 'array'
        AND jsonb_array_length(choices) BETWEEN 1 AND 20
        AND NOT jsonb_path_exists(choices, '$[*] ? (@.type() != "object"
          || !exists(@.account_id) || !exists(@.model)
          || @.account_id.type() != "string" || @.model.type() != "string"
          || @.account_id == "" || @.model == "")')
        AND NOT jsonb_path_exists(choices, {_OLD_KEY_PATH})"""

_NEW = f"""jsonb_typeof(choices) = 'array'
        AND jsonb_array_length(choices) BETWEEN 1 AND 20
        AND NOT jsonb_path_exists(choices, '$[*] ? (@.type() != "object"
          || !exists(@.account_id) || !exists(@.model)
          || @.account_id.type() != "string" || @.model.type() != "string"
          || @.account_id == "" || @.model == "")')
        AND NOT jsonb_path_exists(choices, {_NEW_KEY_PATH})
        AND NOT jsonb_path_exists(choices, {_EFFORT_PATH})"""


def upgrade() -> None:
    op.execute("ALTER TABLE assignment DROP CONSTRAINT ck_assignment_choices")
    op.execute(f"ALTER TABLE assignment ADD CONSTRAINT ck_assignment_choices CHECK ({_NEW})")


def downgrade() -> None:
    op.execute(
        "UPDATE assignment SET choices = (SELECT jsonb_agg(choice - 'effort') "
        "FROM jsonb_array_elements(choices) AS choice) "
        "WHERE jsonb_path_exists(choices, '$[*] ? (exists(@.effort))')"
    )
    op.execute("ALTER TABLE assignment DROP CONSTRAINT ck_assignment_choices")
    op.execute(f"ALTER TABLE assignment ADD CONSTRAINT ck_assignment_choices CHECK ({_OLD})")
