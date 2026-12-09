"""Hide stopped schedules from the list while retaining their administration history."""

from alembic import op
import sqlalchemy as sa

revision = "20261209_archive_schedules"
down_revision = "20261209_unify_care_telegram"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "medication_schedules", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("medication_schedules", "archived_at")
