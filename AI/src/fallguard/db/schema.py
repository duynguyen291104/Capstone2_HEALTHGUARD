"""FallGuard database schema (single source of truth for PostgreSQL and SQLite).

The same ``metadata`` creates the tables on both engines. ``db/schema.sql`` (the file the Docker
image loads on first start) and ``docs/fallguard_ai_2/08_database_vi.md`` are *generated* from it,
and a test fails if they drift.

Entity map::

    cameras 1 ─┐                     ┌─ 1 event_acknowledgements   (who handled the alert, first wins)
               ├─< events 1 ─────────┼─< event_feedback            (reviewer verdicts, kept as history)
    persons 1 ─┘            │        ├─< event_samples             (per-frame telemetry around the fall)
                            │        ├─< escalation_log            (every reminder that was sent)
                            │        └─< calls                     (video calls placed for the alert)
    schema_migrations                                              (applied schema versions)
"""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB

SCHEMA_VERSION = 1

EVENT_STATES = ("NORMAL", "POSSIBLE_FALL", "VERIFYING", "CONFIRMED_FALL", "RECOVERED")
RISK_LEVELS = ("LOW", "MEDIUM", "HIGH")
FEEDBACK_LABELS = ("true_fall", "false_alarm", "uncertain")
ACK_STATUSES = ("acknowledged", "false_alarm", "recovered")
CALL_STATES = ("RINGING", "ACTIVE", "ENDED", "DECLINED", "MISSED", "CANCELLED", "FAILED")

# JSONB on PostgreSQL (indexable, queryable), plain JSON text on SQLite.
JsonType = JSON().with_variant(JSONB(), "postgresql")

metadata = MetaData(
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    }
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _now() -> DateTime:
    return DateTime(timezone=True)


cameras = Table(
    "cameras",
    metadata,
    Column("camera_id", String(128), primary_key=True, comment="Stable id such as CAM-LIVE-01"),
    Column("name", String(256), comment="Human readable name"),
    Column("location", String(256), comment="Room or area the camera watches"),
    Column("created_at", _now(), nullable=False, server_default=func.now()),
    comment="Video sources that produce events.",
)

persons = Table(
    "persons",
    metadata,
    Column("person_id", String(128), primary_key=True, comment="Monitored person identifier"),
    Column("display_name", String(256)),
    Column("created_at", _now(), nullable=False, server_default=func.now()),
    comment="Monitored people (pseudonymous ids; no biometric data).",
)

events = Table(
    "events",
    metadata,
    Column("event_id", String(128), primary_key=True, comment="e.g. FALL-0000000002467-8310D414"),
    Column("camera_id", String(128), ForeignKey("cameras.camera_id", ondelete="SET NULL")),
    Column("person_id", String(128), ForeignKey("persons.person_id", ondelete="SET NULL")),
    Column("state", String(32), nullable=False, comment="Verification state when last updated"),
    Column("risk_level", String(16), nullable=False, comment="State-derived level LOW/MEDIUM/HIGH"),
    Column("risk_score", Float, comment="0-100 evidence score at the last update"),
    Column("fall_probability", Float, nullable=False, server_default="0",
           comment="Smoothed fall probability when the event was recorded"),
    Column("timestamp_ms", BigInteger, nullable=False, server_default="0",
           comment="Position in the source stream or video, in milliseconds"),
    Column("source", String(256), comment="file:..., camera:0, skeleton-api, an uploaded file name"),
    Column("inactive_seconds", Float, nullable=False, server_default="0"),
    Column("self_recovery", Boolean, nullable=False, server_default=false(),
           comment="The person stood up on their own"),
    Column("evidence", JsonType, nullable=False, comment="List of evidence sentences"),
    Column("details", JsonType, nullable=False,
           comment="Everything else the pipeline produced: risk_factors, explanation, activity, ..."),
    Column("snapshot_path", Text, comment="Evidence image under runtime/results"),
    Column("created_at", _now(), nullable=False, server_default=func.now(),
           comment="When the event was first stored (alert time)"),
    Column("updated_at", _now(), nullable=False, server_default=func.now()),
    CheckConstraint(_in("state", EVENT_STATES), name="state_valid"),
    CheckConstraint(_in("risk_level", RISK_LEVELS), name="risk_level_valid"),
    Index("ix_events_created_at", "created_at"),
    Index("ix_events_camera_id", "camera_id"),
    Index("ix_events_state", "state"),
    Index("ix_events_risk_created", "risk_level", "created_at"),
    comment="One row per fall alert. The pipeline updates it as the verification state changes.",
)

event_acknowledgements = Table(
    "event_acknowledgements",
    metadata,
    Column("event_id", String(128), ForeignKey("events.event_id", ondelete="CASCADE"),
           primary_key=True),
    Column("status", String(16), nullable=False),
    Column("acknowledged_by", String(128)),
    Column("acknowledged_at", _now(), nullable=False, server_default=func.now()),
    CheckConstraint(_in("status", ACK_STATUSES), name="status_valid"),
    comment="Who handled an alert and how. At most one row per event: the first response wins.",
)

event_feedback = Table(
    "event_feedback",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("event_id", String(128), ForeignKey("events.event_id", ondelete="CASCADE"),
           nullable=False),
    Column("label", String(16), nullable=False),
    Column("notes", Text),
    Column("reviewer", String(128)),
    Column("created_at", _now(), nullable=False, server_default=func.now()),
    CheckConstraint(_in("label", FEEDBACK_LABELS), name="label_valid"),
    Index("ix_event_feedback_event_id", "event_id"),
    comment="Reviewer verdicts (true fall / false alarm / uncertain). History is kept; the latest wins.",
)

event_samples = Table(
    "event_samples",
    metadata,
    Column("event_id", String(128), ForeignKey("events.event_id", ondelete="CASCADE"),
           primary_key=True),
    Column("t_ms", BigInteger, primary_key=True, comment="Stream position of the sample"),
    Column("sampled_at", _now(), comment="Wall-clock time of the sample"),
    Column("fall_probability", Float),
    Column("smoothed_probability", Float),
    Column("posture", String(16)),
    Column("activity", String(24)),
    Column("activity_probability", Float),
    Column("pose_motion", Float, comment="Median landmark displacement since the previous sample"),
    Column("risk_score", Float),
    Column("state", String(32)),
    Column("pose_quality", Float, comment="Fraction of the 33 landmarks that were valid"),
    comment="Telemetry before and after a fall. Answers 'was the person moving before the fall?'.",
)

escalation_log = Table(
    "escalation_log",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("event_id", String(128), ForeignKey("events.event_id", ondelete="CASCADE"),
           nullable=False),
    Column("step", Integer, nullable=False, comment="1-based position in the escalation policy"),
    Column("target", String(16), comment="primary / secondary / all"),
    Column("sent_at", _now(), nullable=False, server_default=func.now()),
    Index("ix_escalation_log_event_id", "event_id"),
    comment="Every reminder that was sent for an unacknowledged alert.",
)

calls = Table(
    "calls",
    metadata,
    Column("call_id", String(64), primary_key=True),
    Column("event_id", String(128), ForeignKey("events.event_id", ondelete="CASCADE"),
           nullable=False),
    Column("status", String(16), nullable=False),
    Column("caller", String(64)),
    Column("created_at", _now(), nullable=False),
    Column("answered_at", _now()),
    Column("ended_at", _now()),
    Column("duration_seconds", Float),
    Column("end_reason", String(64)),
    Column("media_connected", Boolean, nullable=False, server_default=false()),
    CheckConstraint(_in("status", CALL_STATES), name="status_valid"),
    Index("ix_calls_event_id", "event_id"),
    Index("ix_calls_created_at", "created_at"),
    comment="Audit trail of video calls placed for an alert (no media is ever stored).",
)

schema_migrations = Table(
    "schema_migrations",
    metadata,
    Column("version", Integer, primary_key=True, autoincrement=False),
    Column("name", String(128), nullable=False),
    Column("applied_at", _now(), nullable=False, server_default=func.now()),
    comment="Schema versions that were applied to this database.",
)

TABLES = (
    cameras, persons, events, event_acknowledgements, event_feedback,
    event_samples, escalation_log, calls, schema_migrations,
)
