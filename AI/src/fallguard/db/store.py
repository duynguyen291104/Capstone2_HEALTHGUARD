"""SQLAlchemy-backed event/call store for PostgreSQL and SQLite.

``SqlStore`` implements the interface the rest of FallGuard already used (``upsert_event``,
``get_event``, ``list_events`` ...) on top of the normalised schema in :mod:`fallguard.db.schema`,
and adds the queries the analytics page and the chatbot need. ``SQLiteEventStore`` is the
convenience wrapper for a local file or ``:memory:``; it also upgrades a database written by an
older FallGuard (flat ``events`` table) in place, keeping the old tables as ``*_legacy_v0``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy import and_, case, func, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import URL, Connection, Engine, make_url
from sqlalchemy.pool import StaticPool

from fallguard.db import schema as t

LOGGER = logging.getLogger(__name__)

ACK_STATUSES = frozenset(t.ACK_STATUSES)
FEEDBACK_LABELS = frozenset(t.FEEDBACK_LABELS)


# --------------------------------------------------------------------------- helpers


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    """Normalise to UTC. SQLite keeps no time zone, so every instant must be written (and compared)
    in UTC; a local wall-clock value would silently shift by the UTC offset when read back."""

    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _iso(value: datetime | None) -> str | None:
    aware = _aware(value)
    return aware.isoformat() if aware is not None else None


def _parse(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _aware(value)
    try:
        return _aware(datetime.fromisoformat(str(value)))
    except ValueError:
        return None


def _optional(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _float_or_none(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------------------ store


class SqlStore:
    """Thread-safe repository over one SQLAlchemy engine."""

    def __init__(
        self,
        url: str | URL,
        *,
        create: bool = True,
        echo: bool = False,
        connect_args: Mapping[str, Any] | None = None,
    ) -> None:
        self.url = make_url(url)
        self.dialect = self.url.get_backend_name()
        if self.dialect not in {"sqlite", "postgresql"}:
            raise ValueError(f"Unsupported database backend: {self.dialect}")
        options: dict[str, Any] = {"echo": echo}
        if self.dialect == "sqlite":
            options["connect_args"] = {"check_same_thread": False, "timeout": 5}
            if self.url.database in (None, "", ":memory:"):
                options["poolclass"] = StaticPool
        else:
            options["pool_pre_ping"] = True
            options["pool_size"] = 5
            # Fail fast when the database is down instead of hanging for minutes.
            options["connect_args"] = (
                {} if "connect_timeout" in self.url.query else {"connect_timeout": 10}
            )
        options["connect_args"].update(connect_args or {})
        self.engine: Engine = sa.create_engine(self.url, **options)
        # One shared connection under StaticPool / one writer at a time on SQLite.
        self._lock: Any = threading.RLock() if self.dialect == "sqlite" else contextlib.nullcontext()
        if self.dialect == "sqlite":
            sa.event.listen(self.engine, "connect", self._sqlite_pragmas)
        if create:
            self._prepare()

    # -- connection plumbing ---------------------------------------------------------
    @staticmethod
    def _sqlite_pragmas(connection: Any, _record: Any) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA busy_timeout = 5000")
        cursor.close()

    @contextlib.contextmanager
    def _begin(self) -> Iterator[Connection]:
        with self._lock, self.engine.begin() as connection:
            yield connection

    @contextlib.contextmanager
    def _read(self) -> Iterator[Connection]:
        with self._lock, self.engine.connect() as connection:
            yield connection

    def _insert(self, table: sa.Table) -> Any:
        return (postgresql if self.dialect == "postgresql" else sqlite).insert(table)

    # -- schema ----------------------------------------------------------------------
    def _prepare(self) -> None:
        legacy = self.dialect == "sqlite" and self._has_legacy_tables()
        legacy_rows: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None = None
        if legacy:
            legacy_rows = self._detach_legacy_tables()
        t.metadata.create_all(self.engine)
        if self.dialect == "postgresql":
            self._create_views()
        with self._begin() as connection:
            known = connection.execute(
                select(t.schema_migrations.c.version).where(
                    t.schema_migrations.c.version == t.SCHEMA_VERSION
                )
            ).first()
            if known is None:
                connection.execute(
                    t.schema_migrations.insert().values(
                        version=t.SCHEMA_VERSION, name="normalised schema"
                    )
                )
        if legacy_rows is not None:
            self.import_legacy(*legacy_rows)
            LOGGER.warning(
                "Upgraded a legacy FallGuard database in place (%d events, %d calls); "
                "the old tables were kept as events_legacy_v0 / calls_legacy_v0",
                len(legacy_rows[0]),
                len(legacy_rows[1]),
            )

    def _create_views(self) -> None:
        from fallguard.db.ddl import VIEWS_SQL

        statements = [part.strip() for part in VIEWS_SQL.split(";\n") if part.strip()]
        with self._begin() as connection:
            for statement in statements:
                connection.execute(sa.text(statement))

    def _has_legacy_tables(self) -> bool:
        inspector = sa.inspect(self.engine)
        if not inspector.has_table("events"):
            return False
        return "evidence_json" in {column["name"] for column in inspector.get_columns("events")}

    def _detach_legacy_tables(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Rename the old flat tables out of the way and return their rows."""

        with self._begin() as connection:
            events = [dict(row._mapping) for row in connection.execute(sa.text("SELECT * FROM events"))]
            has_calls = sa.inspect(connection).has_table("calls")
            calls = (
                [dict(row._mapping) for row in connection.execute(sa.text("SELECT * FROM calls"))]
                if has_calls
                else []
            )
            connection.execute(sa.text("ALTER TABLE events RENAME TO events_legacy_v0"))
            if has_calls:
                connection.execute(sa.text("ALTER TABLE calls RENAME TO calls_legacy_v0"))
        return events, calls

    def import_legacy(
        self,
        events: Sequence[Mapping[str, Any]],
        calls: Sequence[Mapping[str, Any]] = (),
    ) -> int:
        """Copy rows of the old flat schema (see ``db/legacy.py``) into the normalised tables."""

        import json

        imported = 0
        for old in events:
            evidence = json.loads(old.get("evidence_json") or "[]")
            metadata = json.loads(old.get("metadata_json") or "{}")
            self.upsert_event(
                {
                    "event_id": old["event_id"],
                    "state": old["state"],
                    "risk_level": old["risk_level"],
                    "timestamp_ms": old["timestamp_ms"],
                    "camera_id": old.get("camera_id"),
                    "person_id": old.get("person_id"),
                    "source": old.get("source"),
                    "fall_probability": old.get("fall_probability") or 0.0,
                    "inactive_seconds": old.get("inactive_seconds") or 0.0,
                    "self_recovery": bool(old.get("self_recovery")),
                    "evidence": evidence,
                    "metadata": metadata,
                    "created_at": old.get("created_at"),
                    "updated_at": old.get("updated_at"),
                }
            )
            with self._begin() as connection:
                if old.get("feedback_label"):
                    connection.execute(
                        t.event_feedback.insert().values(
                            event_id=old["event_id"],
                            label=old["feedback_label"],
                            notes=old.get("feedback_notes"),
                            reviewer=old.get("feedback_reviewer"),
                            created_at=_parse(old.get("feedback_at")) or _utcnow(),
                        )
                    )
                if old.get("ack_status"):
                    connection.execute(
                        t.event_acknowledgements.insert().values(
                            event_id=old["event_id"],
                            status=old["ack_status"],
                            acknowledged_by=old.get("ack_by"),
                            acknowledged_at=_parse(old.get("ack_at")) or _utcnow(),
                        )
                    )
                for step in range(1, int(old.get("escalation_level") or 0) + 1):
                    connection.execute(
                        t.escalation_log.insert().values(event_id=old["event_id"], step=step)
                    )
            imported += 1
        for call in calls:
            with contextlib.suppress(Exception):  # an orphan call row must not abort the import
                self.upsert_call(call)
        return imported

    # -- events ----------------------------------------------------------------------
    def upsert_event(self, event: Mapping[str, Any]) -> dict[str, Any]:
        event_id = str(event.get("event_id") or "").strip()
        if not event_id:
            raise ValueError("event_id is required")
        now = _utcnow()
        details = dict(event.get("metadata") or {})
        camera, person = _optional(event.get("camera_id")), _optional(event.get("person_id"))
        values = {
            "event_id": event_id,
            "camera_id": camera,
            "person_id": person,
            "state": str(event.get("state") or "CONFIRMED_FALL"),
            "risk_level": str(event.get("risk_level") or "HIGH"),
            "risk_score": _float_or_none(details.get("risk_score")),
            "fall_probability": float(
                event.get("fall_probability", details.get("smoothed_fall_probability", 0.0)) or 0.0
            ),
            "timestamp_ms": int(event.get("timestamp_ms") or 0),
            "source": _optional(event.get("source")),
            "inactive_seconds": float(event.get("inactive_seconds") or 0.0),
            "self_recovery": bool(event.get("self_recovery", False)),
            "evidence": list(event.get("evidence") or []),
            "details": details,
            "snapshot_path": _optional(details.get("snapshot_path")),
            "created_at": _parse(event.get("created_at")) or now,
            "updated_at": _parse(event.get("updated_at")) or now,
        }
        with self._begin() as connection:
            if camera:
                connection.execute(
                    self._insert(t.cameras).values(camera_id=camera).on_conflict_do_nothing()
                )
            if person:
                connection.execute(
                    self._insert(t.persons).values(person_id=person).on_conflict_do_nothing()
                )
            statement = self._insert(t.events).values(**values)
            excluded = statement.excluded
            statement = statement.on_conflict_do_update(
                index_elements=[t.events.c.event_id],
                set_={
                    "state": excluded.state,
                    "risk_level": excluded.risk_level,
                    "risk_score": excluded.risk_score,
                    "fall_probability": excluded.fall_probability,
                    "timestamp_ms": excluded.timestamp_ms,
                    "camera_id": func.coalesce(excluded.camera_id, t.events.c.camera_id),
                    "person_id": func.coalesce(excluded.person_id, t.events.c.person_id),
                    "source": func.coalesce(excluded.source, t.events.c.source),
                    "inactive_seconds": excluded.inactive_seconds,
                    "self_recovery": excluded.self_recovery,
                    "evidence": excluded.evidence,
                    "details": excluded.details,
                    "snapshot_path": func.coalesce(excluded.snapshot_path, t.events.c.snapshot_path),
                    "updated_at": excluded.updated_at,
                },
            )
            connection.execute(statement)
        stored = self.get_event(event_id)
        if stored is None:  # pragma: no cover - defensive
            raise RuntimeError("Event write did not persist")
        return stored

    save = upsert_event

    def get_event(self, event_id: str) -> dict[str, Any] | None:
        with self._read() as connection:
            row = connection.execute(
                select(t.events).where(t.events.c.event_id == event_id)
            ).first()
            if row is None:
                return None
            return self._events_from_rows(connection, [row])[0]

    get = get_event

    def _filters(
        self,
        *,
        state: str | None = None,
        risk_level: str | None = None,
        camera_id: str | None = None,
        person_id: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        acknowledged: bool | None = None,
        min_risk_score: float | None = None,
        verdict: str | None = None,
    ) -> list[Any]:
        events = t.events.c
        clauses: list[Any] = []
        if state is not None:
            clauses.append(events.state == state)
        if risk_level is not None:
            clauses.append(events.risk_level == risk_level)
        if camera_id is not None:
            clauses.append(events.camera_id == camera_id)
        if person_id is not None:
            clauses.append(events.person_id == person_id)
        if since is not None:
            clauses.append(events.created_at >= _aware(since))
        if until is not None:
            clauses.append(events.created_at < _aware(until))
        if min_risk_score is not None:
            clauses.append(events.risk_score >= min_risk_score)
        if verdict is not None:
            latest = (
                select(func.max(t.event_feedback.c.id)).group_by(t.event_feedback.c.event_id)
            )
            clauses.append(
                events.event_id.in_(
                    select(t.event_feedback.c.event_id).where(
                        t.event_feedback.c.id.in_(latest), t.event_feedback.c.label == verdict
                    )
                )
            )
        if acknowledged is not None:
            acked = select(t.event_acknowledgements.c.event_id)
            clauses.append(events.event_id.in_(acked) if acknowledged else ~events.event_id.in_(acked))
        return clauses

    def list_events(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        order: str = "recent",
        **filters: Any,
    ) -> list[dict[str, Any]]:
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        if offset < 0:
            raise ValueError("offset must be non-negative")
        return self.query_events(limit=limit, offset=offset, order=order, **filters)

    list = list_events

    def query_events(
        self,
        *,
        limit: int | None = None,
        offset: int = 0,
        order: str = "recent",
        **filters: Any,
    ) -> list[dict[str, Any]]:
        """Like ``list_events`` without the 500-row cap (analytics and the chatbot)."""

        events = t.events.c
        statement = select(t.events).where(and_(sa.true(), *self._filters(**filters)))
        if order == "risk":
            statement = statement.order_by(events.risk_score.desc().nulls_last(), events.created_at.desc())
        elif order == "oldest":
            statement = statement.order_by(events.created_at.asc())
        else:
            statement = statement.order_by(events.timestamp_ms.desc(), events.created_at.desc())
        if limit is not None:
            statement = statement.limit(limit).offset(offset)
        with self._read() as connection:
            rows = connection.execute(statement).all()
            return self._events_from_rows(connection, rows)

    def count_events(self, **filters: Any) -> int:
        statement = (
            select(func.count())
            .select_from(t.events)
            .where(and_(sa.true(), *self._filters(**filters)))
        )
        with self._read() as connection:
            return int(connection.execute(statement).scalar_one())

    def _events_from_rows(self, connection: Connection, rows: Sequence[Any]) -> list[dict[str, Any]]:
        ids = [row.event_id for row in rows]
        acknowledgements: dict[str, dict[str, Any]] = {}
        feedback: dict[str, dict[str, Any]] = {}
        levels: dict[str, int] = {}
        if ids:
            for ack in connection.execute(
                select(t.event_acknowledgements).where(t.event_acknowledgements.c.event_id.in_(ids))
            ):
                acknowledgements[ack.event_id] = {
                    "status": ack.status,
                    "by": ack.acknowledged_by,
                    "at": _iso(ack.acknowledged_at),
                }
            for item in connection.execute(
                select(t.event_feedback)
                .where(t.event_feedback.c.event_id.in_(ids))
                .order_by(t.event_feedback.c.id)
            ):
                feedback[item.event_id] = {  # ordered by id, so the latest verdict wins
                    "label": item.label,
                    "notes": item.notes,
                    "reviewer": item.reviewer,
                    "created_at": _iso(item.created_at),
                }
            for event_id, level in connection.execute(
                select(t.escalation_log.c.event_id, func.max(t.escalation_log.c.step))
                .where(t.escalation_log.c.event_id.in_(ids))
                .group_by(t.escalation_log.c.event_id)
            ):
                levels[event_id] = int(level)
        return [
            {
                "event_id": row.event_id,
                "state": row.state,
                "risk_level": row.risk_level,
                "risk_score": row.risk_score,
                "timestamp_ms": int(row.timestamp_ms),
                "camera_id": row.camera_id,
                "person_id": row.person_id,
                "source": row.source,
                "fall_probability": float(row.fall_probability),
                "inactive_seconds": float(row.inactive_seconds),
                "self_recovery": bool(row.self_recovery),
                "evidence": list(row.evidence or []),
                "metadata": dict(row.details or {}),
                "snapshot_path": row.snapshot_path,
                "created_at": _iso(row.created_at),
                "updated_at": _iso(row.updated_at),
                "escalation_level": levels.get(row.event_id, 0),
                "acknowledgement": acknowledgements.get(row.event_id),
                "feedback": feedback.get(row.event_id),
            }
            for row in rows
        ]

    # -- reviewer feedback and acknowledgement --------------------------------------------
    def add_feedback(
        self,
        event_id: str,
        *,
        label: str,
        notes: str | None = None,
        reviewer: str | None = None,
    ) -> dict[str, Any] | None:
        if label not in FEEDBACK_LABELS:
            raise ValueError("Unsupported feedback label")
        with self._begin() as connection:
            exists = connection.execute(
                select(t.events.c.event_id).where(t.events.c.event_id == event_id)
            ).first()
            if exists is None:
                return None
            connection.execute(
                t.event_feedback.insert().values(
                    event_id=event_id, label=label, notes=notes, reviewer=reviewer
                )
            )
            connection.execute(
                t.events.update().where(t.events.c.event_id == event_id).values(updated_at=_utcnow())
            )
        return self.get_event(event_id)

    feedback = add_feedback

    def acknowledge(
        self,
        event_id: str,
        *,
        status: str,
        by: str | None = None,
    ) -> dict[str, Any] | None:
        """Record who handled an alert. The first response wins; later ones change nothing."""

        if status not in ACK_STATUSES:
            raise ValueError("Unsupported acknowledgement status")
        with self._begin() as connection:
            exists = connection.execute(
                select(t.events.c.event_id).where(t.events.c.event_id == event_id)
            ).first()
            if exists is None:
                return None
            inserted = connection.execute(
                self._insert(t.event_acknowledgements)
                .values(event_id=event_id, status=status, acknowledged_by=by)
                .on_conflict_do_nothing(index_elements=[t.event_acknowledgements.c.event_id])
                .returning(t.event_acknowledgements.c.event_id)
            ).first()
            if inserted is not None and status == "false_alarm":
                feedback = connection.execute(
                    select(t.event_feedback.c.id).where(t.event_feedback.c.event_id == event_id)
                ).first()
                if feedback is None:
                    connection.execute(
                        t.event_feedback.insert().values(
                            event_id=event_id, label="false_alarm", reviewer=by
                        )
                    )
        return self.get_event(event_id)

    def set_escalation_level(self, event_id: str, level: int, target: str | None = None) -> None:
        with self._begin() as connection:
            current = connection.execute(
                select(func.max(t.escalation_log.c.step)).where(t.escalation_log.c.event_id == event_id)
            ).scalar_one()
            if int(level) > int(current or 0):
                connection.execute(
                    t.escalation_log.insert().values(event_id=event_id, step=int(level), target=target)
                )

    def list_unacknowledged(self, *, since_iso: str) -> list[dict[str, Any]]:
        """Confirmed falls created after ``since_iso`` that nobody has handled yet."""

        since = _parse(since_iso)
        events = t.events.c
        statement = (
            select(t.events)
            .where(events.state == "CONFIRMED_FALL")
            .where(~events.event_id.in_(select(t.event_acknowledgements.c.event_id)))
            .where(~events.event_id.in_(select(t.event_feedback.c.event_id)))
            .where(events.created_at >= since)
            .order_by(events.created_at.asc())
        )
        with self._read() as connection:
            return self._events_from_rows(connection, connection.execute(statement).all())

    def summary(self) -> dict[str, Any]:
        events = t.events.c
        latest = (
            select(func.max(t.event_feedback.c.id).label("fid"))
            .group_by(t.event_feedback.c.event_id)
            .subquery()
        )
        false_alarms = (
            select(func.count())
            .select_from(t.event_feedback.join(latest, t.event_feedback.c.id == latest.c.fid))
            .where(t.event_feedback.c.label == "false_alarm")
            .scalar_subquery()
        )
        statement = select(
            func.count(),
            func.coalesce(func.sum(case((events.risk_level == "HIGH", 1), else_=0)), 0),
            func.coalesce(
                func.sum(case(((events.state == "RECOVERED") | (events.self_recovery.is_(True)), 1), else_=0)),
                0,
            ),
            false_alarms,
            func.coalesce(func.avg(events.inactive_seconds), 0.0),
        ).select_from(t.events)
        with self._read() as connection:
            total, high, recovered, false_count, inactive = connection.execute(statement).one()
        return {
            "total_events": int(total or 0),
            "high_risk": int(high or 0),
            "recovered": int(recovered or 0),
            "false_alarms": int(false_count or 0),
            "average_inactive_seconds": float(inactive or 0.0),
        }

    # -- telemetry around a fall -------------------------------------------------------
    def record_samples(self, event_id: str, samples: Sequence[Mapping[str, Any]]) -> int:
        """Store per-frame telemetry for an event. Existing ``(event_id, t_ms)`` rows are kept."""

        rows = [
            {
                "event_id": event_id,
                "t_ms": int(sample["t_ms"]),
                "sampled_at": _parse(sample.get("sampled_at")),
                "fall_probability": _float_or_none(sample.get("fall_probability")),
                "smoothed_probability": _float_or_none(sample.get("smoothed_probability")),
                "posture": _optional(sample.get("posture")),
                "activity": _optional(sample.get("activity")),
                "activity_probability": _float_or_none(sample.get("activity_probability")),
                "pose_motion": _float_or_none(sample.get("pose_motion")),
                "risk_score": _float_or_none(sample.get("risk_score")),
                "state": _optional(sample.get("state")),
                "pose_quality": _float_or_none(sample.get("pose_quality")),
            }
            for sample in samples
            if sample.get("t_ms") is not None
        ]
        if not rows:
            return 0
        with self._begin() as connection:
            for start in range(0, len(rows), 500):
                connection.execute(
                    self._insert(t.event_samples)
                    .values(rows[start : start + 500])
                    .on_conflict_do_nothing(
                        index_elements=[t.event_samples.c.event_id, t.event_samples.c.t_ms]
                    )
                )
        return len(rows)

    def get_samples(
        self,
        event_id: str,
        *,
        from_ms: int | None = None,
        to_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        samples = t.event_samples.c
        statement = select(t.event_samples).where(samples.event_id == event_id)
        if from_ms is not None:
            statement = statement.where(samples.t_ms >= from_ms)
        if to_ms is not None:
            statement = statement.where(samples.t_ms <= to_ms)
        with self._read() as connection:
            rows = connection.execute(statement.order_by(samples.t_ms)).all()
        return [
            {
                "t_ms": int(row.t_ms),
                "sampled_at": _iso(row.sampled_at),
                "fall_probability": row.fall_probability,
                "smoothed_probability": row.smoothed_probability,
                "posture": row.posture,
                "activity": row.activity,
                "activity_probability": row.activity_probability,
                "pose_motion": row.pose_motion,
                "risk_score": row.risk_score,
                "state": row.state,
                "pose_quality": row.pose_quality,
            }
            for row in rows
        ]

    # -- video calls -------------------------------------------------------------------
    def upsert_call(self, call: Mapping[str, Any]) -> None:
        values = {
            "call_id": str(call["call_id"]),
            "event_id": str(call["event_id"]),
            "status": str(call["status"]),
            "caller": _optional(call.get("caller")),
            "created_at": _parse(call.get("created_at")) or _utcnow(),
            "answered_at": _parse(call.get("answered_at")),
            "ended_at": _parse(call.get("ended_at")),
            "duration_seconds": _float_or_none(call.get("duration_seconds")),
            "end_reason": _optional(call.get("end_reason")),
            "media_connected": bool(call.get("media_connected", False)),
        }
        with self._begin() as connection:
            statement = self._insert(t.calls).values(**values)
            excluded = statement.excluded
            connection.execute(
                statement.on_conflict_do_update(
                    index_elements=[t.calls.c.call_id],
                    set_={
                        "status": excluded.status,
                        "answered_at": excluded.answered_at,
                        "ended_at": excluded.ended_at,
                        "duration_seconds": excluded.duration_seconds,
                        "end_reason": excluded.end_reason,
                        "media_connected": excluded.media_connected,
                    },
                )
            )

    @staticmethod
    def _call_dict(row: Any) -> dict[str, Any]:
        return {
            "call_id": row.call_id,
            "event_id": row.event_id,
            "status": row.status,
            "caller": row.caller,
            "created_at": _iso(row.created_at),
            "answered_at": _iso(row.answered_at),
            "ended_at": _iso(row.ended_at),
            "duration_seconds": row.duration_seconds,
            "end_reason": row.end_reason,
            "media_connected": bool(row.media_connected),
        }

    def get_call(self, call_id: str) -> dict[str, Any] | None:
        with self._read() as connection:
            row = connection.execute(select(t.calls).where(t.calls.c.call_id == call_id)).first()
        return self._call_dict(row) if row is not None else None

    def list_calls(
        self,
        *,
        limit: int = 50,
        event_id: str | None = None,
        group_id: str | None = None,
        since: datetime | None = None,
    ) -> list[dict[str, Any]]:
        statement = select(t.calls).order_by(t.calls.c.created_at.desc()).limit(int(limit))
        if group_id is not None:
            statement = statement.where(t.calls.c.caller.startswith(group_id + ":", autoescape=True))
        if event_id:
            statement = statement.where(t.calls.c.event_id == event_id)
        if since is not None:
            statement = statement.where(t.calls.c.created_at >= _aware(since))
        with self._read() as connection:
            return [self._call_dict(row) for row in connection.execute(statement)]

    def close_stale_calls(self, *, reason: str, now_iso: str) -> int:
        """Close calls left RINGING/ACTIVE by a previous process (it can no longer end them)."""

        now = _parse(now_iso) or _utcnow()
        with self._begin() as connection:
            rows = connection.execute(
                select(t.calls.c.call_id, t.calls.c.answered_at).where(
                    t.calls.c.status.in_(("RINGING", "ACTIVE"))
                )
            ).all()
            for row in rows:
                answered = _aware(row.answered_at)
                duration = round(max(0.0, (now - answered).total_seconds()), 1) if answered else None
                connection.execute(
                    t.calls.update()
                    .where(t.calls.c.call_id == row.call_id)
                    .values(status="FAILED", end_reason=reason, ended_at=now, duration_seconds=duration)
                )
        return len(rows)

    # -- housekeeping --------------------------------------------------------------------
    def ping(self) -> bool:
        try:
            with self._read() as connection:
                return connection.execute(sa.text("SELECT 1")).scalar_one() == 1
        except sa.exc.SQLAlchemyError:
            return False

    def table_counts(self) -> dict[str, int]:
        with self._read() as connection:
            return {
                table.name: int(connection.execute(select(func.count()).select_from(table)).scalar_one())
                for table in t.TABLES
            }

    def close(self) -> None:
        self.engine.dispose()


# ------------------------------------------------------------------- SQLite convenience


class SQLiteEventStore(SqlStore):
    """``SqlStore`` over a local SQLite file (or ``:memory:``).

    A database created by an older FallGuard is upgraded in place on first open.
    """

    def __init__(self, path: str | Path = "runtime/fallguard.db") -> None:
        text = str(path)
        if text == ":memory:":
            url = "sqlite+pysqlite:///:memory:"
        else:
            Path(text).parent.mkdir(parents=True, exist_ok=True)
            url = f"sqlite+pysqlite:///{Path(text).resolve().as_posix()}"
        self.path = text
        super().__init__(url)


def open_store(runtime_dir: str | Path, environ: Mapping[str, str] | None = None) -> SqlStore:
    """PostgreSQL when ``FALLGUARD_DATABASE_URL`` is set, else the local SQLite file."""

    env = os.environ if environ is None else environ
    url = (env.get("FALLGUARD_DATABASE_URL") or "").strip()
    if url:
        LOGGER.info("Using the external database %s", make_url(url).render_as_string(hide_password=True))
        return SqlStore(url)
    return SQLiteEventStore(Path(runtime_dir) / "fallguard.db")


__all__ = ["SQLiteEventStore", "SqlStore", "open_store"]
