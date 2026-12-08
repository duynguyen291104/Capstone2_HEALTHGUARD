"""Generate the PostgreSQL DDL (tables, indexes, comments, views) from the SQLAlchemy schema."""

from __future__ import annotations

from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable, SetColumnComment, SetTableComment

from fallguard.db.schema import SCHEMA_VERSION, metadata

# Read-only views that make the database pleasant to browse (Adminer, psql, BI tools).
VIEWS_SQL = """\
CREATE OR REPLACE VIEW v_event_overview AS
SELECT e.event_id,
       e.created_at,
       e.camera_id,
       e.person_id,
       e.state,
       e.risk_level,
       e.risk_score,
       e.fall_probability,
       a.status                                             AS ack_status,
       a.acknowledged_by,
       a.acknowledged_at,
       EXTRACT(EPOCH FROM (a.acknowledged_at - e.created_at)) AS response_seconds,
       (SELECT f.label FROM event_feedback f
         WHERE f.event_id = e.event_id ORDER BY f.id DESC LIMIT 1) AS verdict,
       COALESCE((SELECT MAX(l.step) FROM escalation_log l
                  WHERE l.event_id = e.event_id), 0)        AS escalation_level,
       (SELECT COUNT(*) FROM calls c WHERE c.event_id = e.event_id) AS calls_placed
  FROM events e
  LEFT JOIN event_acknowledgements a USING (event_id);

COMMENT ON VIEW v_event_overview IS
  'One row per event with its acknowledgement, latest reviewer verdict, escalation level and calls.';

CREATE OR REPLACE VIEW v_unacknowledged_events AS
SELECT * FROM v_event_overview
 WHERE ack_status IS NULL AND state = 'CONFIRMED_FALL'
 ORDER BY created_at DESC;

COMMENT ON VIEW v_unacknowledged_events IS
  'Confirmed falls that nobody has handled yet.';

CREATE OR REPLACE VIEW v_daily_summary AS
SELECT date_trunc('day', created_at)                          AS day,
       COUNT(*)                                               AS events,
       COUNT(*) FILTER (WHERE risk_level = 'HIGH')            AS high_risk,
       COUNT(*) FILTER (WHERE ack_status IS NULL)             AS unacknowledged,
       COUNT(*) FILTER (WHERE verdict = 'false_alarm')        AS false_alarms,
       ROUND(AVG(response_seconds)::numeric, 1)               AS avg_response_seconds
  FROM v_event_overview
 GROUP BY 1
 ORDER BY 1 DESC;

COMMENT ON VIEW v_daily_summary IS 'Per-day counts for dashboards and reports.';
"""


def create_statements() -> list[str]:
    """Every statement that builds the schema on PostgreSQL, in dependency order."""

    dialect = postgresql.dialect()
    statements: list[str] = []
    for table in metadata.sorted_tables:
        statements.append(str(CreateTable(table, if_not_exists=True).compile(dialect=dialect)).strip())
        for index in sorted(table.indexes, key=lambda item: item.name or ""):
            statements.append(str(CreateIndex(index, if_not_exists=True).compile(dialect=dialect)).strip())
        if table.comment:
            statements.append(str(SetTableComment(table).compile(dialect=dialect)).strip())
        for column in table.columns:
            if column.comment:
                statements.append(str(SetColumnComment(column).compile(dialect=dialect)).strip())
    return statements


def generate_schema_sql() -> str:
    header = (
        f"-- FallGuard database schema v{SCHEMA_VERSION} (PostgreSQL 16)\n"
        "-- GENERATED from src/fallguard/db/schema.py: do not edit by hand.\n"
        "-- Regenerate with:  fallguard db schema > db/schema.sql\n"
        "-- Docker loads this file the first time the database volume is created.\n\n"
    )
    body = ";\n\n".join(create_statements()) + ";\n\n"
    seed = (
        "INSERT INTO schema_migrations (version, name) "
        f"VALUES ({SCHEMA_VERSION}, 'normalised schema') ON CONFLICT DO NOTHING;\n\n"
    )
    return header + body + seed + VIEWS_SQL
