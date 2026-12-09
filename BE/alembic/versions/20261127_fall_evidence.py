"""Keep evidence and the level of certainty with each fall alert."""
from alembic import op
import sqlalchemy as sa

revision = "20261127_fall_evidence"
down_revision = "20261113_fall_alerts"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("fall_alerts", sa.Column("outcome", sa.String(12), nullable=False, server_default="confirmed"))
    op.add_column("fall_alerts", sa.Column("camera_name", sa.String(80)))
    op.add_column("fall_alerts", sa.Column("clip_ms", sa.Integer()))
    op.add_column("fall_alerts", sa.Column("snapshot", sa.LargeBinary()))


def downgrade():
    for name in ("snapshot", "clip_ms", "camera_name", "outcome"):
        op.drop_column("fall_alerts", name)
