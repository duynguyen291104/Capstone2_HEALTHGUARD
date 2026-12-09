"""Allow monitoring alerts for a care group without selecting an elder."""

from alembic import op
import sqlalchemy as sa

revision = "20261209_group_ai_workspace"
down_revision = "20261209_archive_schedules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("fallguard_deliveries") as batch:
        batch.alter_column("elder_id", existing_type=sa.Uuid(), nullable=True)


def downgrade() -> None:
    # Group alerts have no elder to restore into the old required column.
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT count(*) FROM fallguard_deliveries WHERE elder_id IS NULL")):
        raise RuntimeError("Group monitoring alerts must be retained; cannot restore required elder_id.")
    with op.batch_alter_table("fallguard_deliveries") as batch:
        batch.alter_column("elder_id", existing_type=sa.Uuid(), nullable=False)
