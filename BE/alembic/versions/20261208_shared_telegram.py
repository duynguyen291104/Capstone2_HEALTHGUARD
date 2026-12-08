"""Durable fall alerts through the existing HealthGuard bot.

Revision ID: 20261208_shared_telegram
Revises: e6f162c4c514
"""

from alembic import op
import sqlalchemy as sa

revision = "20261208_shared_telegram"
down_revision = "e6f162c4c514"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "fallguard_deliveries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("event_id", sa.String(128), nullable=False),
        sa.Column("stage", sa.String(80), nullable=False),
        sa.Column(
            "owner_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "elder_id",
            sa.Uuid(),
            sa.ForeignKey("elder_profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "group_id",
            sa.Uuid(),
            sa.ForeignKey("care_groups.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("photo", sa.LargeBinary()),
        sa.Column("reply_markup", sa.JSON()),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("delivered", sa.Boolean(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider_message_id", sa.String(64)),
        sa.Column("error", sa.Text()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("event_id", "stage", "owner_user_id"),
    )


def downgrade():
    op.drop_table("fallguard_deliveries")
