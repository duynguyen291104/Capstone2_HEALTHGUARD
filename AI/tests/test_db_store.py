"""Database contract tests: the same suite runs on SQLite and on a real PostgreSQL 16.

PostgreSQL comes from an embedded server (``pgserver``) so no Docker is needed. To run the suite
against the Docker container instead, point ``FALLGUARD_TEST_DATABASE_URL`` at it; every test then
works inside its own throw-away schema, so nothing in the real tables is touched.
"""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError, StatementError
from typer.testing import CliRunner

from fallguard.cli import app as cli_app
from fallguard.db import SCHEMA_VERSION, SQLiteEventStore, SqlStore, open_store
from fallguard.db.ddl import generate_schema_sql
from fallguard.db.schema import TABLES

BACKENDS = ["sqlite-memory", "sqlite-file", "postgres"]



@pytest.fixture(params=BACKENDS)
def store(request: pytest.FixtureRequest, make_store: Any) -> SqlStore:
    return make_store(request.param)


def is_postgres(store: SqlStore) -> bool:
    return store.dialect == "postgresql"


def make_event(event_id: str = "FALL-1", **overrides: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "event_id": event_id,
        "state": "CONFIRMED_FALL",
        "risk_level": "HIGH",
        "timestamp_ms": 1_000,
        "camera_id": "CAM-01",
        "person_id": "P-01",
        "source": "file:fall.mp4",
        "fall_probability": 0.97,
        "inactive_seconds": 4.5,
        "evidence": ["Điểm rủi ro cao", "Nằm bất động"],
        "metadata": {"risk_score": 88.5, "activity": "LYING_STILL", "snapshot_path": "snap/e.jpg"},
    }
    event.update(overrides)
    return event


# ------------------------------------------------------------------------ events


def test_event_round_trip_creates_camera_and_person(store: SqlStore) -> None:
    saved = store.upsert_event(make_event())
    assert (saved["event_id"], saved["state"], saved["risk_level"]) == ("FALL-1", "CONFIRMED_FALL", "HIGH")
    assert saved["risk_score"] == 88.5 and saved["fall_probability"] == pytest.approx(0.97)
    assert saved["evidence"] == ["Điểm rủi ro cao", "Nằm bất động"]  # unicode survives
    assert saved["metadata"]["activity"] == "LYING_STILL"
    assert saved["snapshot_path"] == "snap/e.jpg"
    assert saved["acknowledgement"] is None and saved["feedback"] is None
    assert saved["escalation_level"] == 0
    assert datetime.fromisoformat(saved["created_at"]).tzinfo is not None  # timezone-aware
    counts = store.table_counts()
    assert (counts["cameras"], counts["persons"], counts["events"]) == (1, 1, 1)


def test_updates_keep_created_at_and_never_blank_known_fields(store: SqlStore) -> None:
    first = store.upsert_event(make_event())
    again = store.upsert_event(
        make_event(state="RECOVERED", risk_level="LOW", camera_id=None, person_id=None, source=None,
                   metadata={"risk_score": 12.0})
    )
    assert again["state"] == "RECOVERED" and again["risk_score"] == 12.0
    assert again["created_at"] == first["created_at"]  # the alert time never moves
    assert (again["camera_id"], again["person_id"], again["source"]) == ("CAM-01", "P-01", "file:fall.mp4")
    assert again["snapshot_path"] == "snap/e.jpg"  # a later update without a path keeps the evidence
    assert store.count_events() == 1


def test_database_rejects_values_outside_the_vocabulary(store: SqlStore) -> None:
    with pytest.raises((IntegrityError, StatementError)):
        store.upsert_event(make_event("BAD-1", state="EXPLODED"))
    with pytest.raises((IntegrityError, StatementError)):
        store.upsert_event(make_event("BAD-2", risk_level="EXTREME"))
    with pytest.raises(ValueError):
        store.upsert_event({"event_id": "  "})
    assert store.count_events() == 0


def test_acknowledgement_is_first_wins_and_survives_updates(store: SqlStore) -> None:
    store.upsert_event(make_event())
    first = store.acknowledge("FALL-1", status="acknowledged", by="an")
    second = store.acknowledge("FALL-1", status="false_alarm", by="binh")
    assert first is not None and second is not None
    assert second["acknowledgement"]["status"] == "acknowledged"
    assert second["acknowledgement"]["by"] == "an"
    assert store.upsert_event(make_event(state="RECOVERED"))["acknowledgement"]["by"] == "an"
    assert store.acknowledge("MISSING", status="acknowledged") is None
    with pytest.raises(ValueError):
        store.acknowledge("FALL-1", status="bogus")


def test_feedback_keeps_history_and_the_latest_verdict_wins(store: SqlStore) -> None:
    store.upsert_event(make_event("E1"))
    store.upsert_event(make_event("E2", timestamp_ms=2_000))
    store.add_feedback("E1", label="uncertain", reviewer="an")
    latest = store.add_feedback("E1", label="false_alarm", notes="đang ngồi", reviewer="binh")
    assert latest is not None and latest["feedback"]["label"] == "false_alarm"
    assert latest["feedback"]["notes"] == "đang ngồi"
    assert store.table_counts()["event_feedback"] == 2  # both verdicts are kept
    store.add_feedback("E2", label="true_fall")
    summary = store.summary()
    assert summary["false_alarms"] == 1  # E1's latest verdict only; E2 is a true fall
    assert store.add_feedback("NOPE", label="true_fall") is None
    with pytest.raises(ValueError):
        store.add_feedback("E1", label="maybe")


def test_listing_filters_ordering_and_counts(store: SqlStore) -> None:
    now = datetime.now(UTC)
    for index, (level, state, camera) in enumerate(
        [("HIGH", "CONFIRMED_FALL", "CAM-A"), ("MEDIUM", "VERIFYING", "CAM-A"),
         ("LOW", "RECOVERED", "CAM-B"), ("HIGH", "CONFIRMED_FALL", "CAM-B")]
    ):
        store.upsert_event(
            make_event(
                f"E{index}", risk_level=level, state=state, camera_id=camera, timestamp_ms=index * 1000,
                created_at=(now - timedelta(hours=10 - index * 3)).isoformat(),
                metadata={"risk_score": [90, 50, 10, 70][index]},
            )
        )
    assert [e["event_id"] for e in store.list_events()] == ["E3", "E2", "E1", "E0"]  # newest stream position first
    assert [e["event_id"] for e in store.list_events(order="risk")] == ["E0", "E3", "E1", "E2"]
    assert {e["event_id"] for e in store.list_events(risk_level="HIGH")} == {"E0", "E3"}
    assert {e["event_id"] for e in store.list_events(camera_id="CAM-B")} == {"E2", "E3"}
    assert {e["event_id"] for e in store.list_events(state="VERIFYING")} == {"E1"}
    recent = store.list_events(since=now - timedelta(hours=5))
    assert {e["event_id"] for e in recent} == {"E2", "E3"}  # created 4 h and 1 h ago
    assert {e["event_id"] for e in store.list_events(until=now - timedelta(hours=5))} == {"E0", "E1"}
    assert store.count_events(risk_level="HIGH") == 2 and store.count_events() == 4
    assert [e["event_id"] for e in store.list_events(limit=1, offset=1)] == ["E2"]
    assert {e["event_id"] for e in store.list_events(min_risk_score=60)} == {"E0", "E3"}
    for bad in ({"limit": 0}, {"limit": 501}, {"offset": -1}):
        with pytest.raises(ValueError):
            store.list_events(**bad)


def test_instants_survive_any_time_zone_on_every_backend(store: SqlStore) -> None:
    """Regression: SQLite drops the offset, which used to shift non-UTC times by the UTC offset."""

    from datetime import timezone

    vietnam = timezone(timedelta(hours=7))
    moment = datetime(2026, 11, 25, 13, 0, tzinfo=vietnam)  # 06:00 UTC
    store.upsert_event(make_event("TZ-1", created_at=moment.isoformat()))
    saved = store.get_event("TZ-1")
    assert saved is not None
    assert datetime.fromisoformat(saved["created_at"]) == moment  # the same instant ...
    assert saved["created_at"].endswith("+00:00")  # ... always reported in UTC
    inside = store.list_events(since=moment - timedelta(minutes=1), until=moment + timedelta(minutes=1))
    assert [e["event_id"] for e in inside] == ["TZ-1"]
    assert store.list_events(since=moment + timedelta(minutes=1)) == []
    assert store.list_events(until=moment - timedelta(minutes=1)) == []
    store.upsert_call({"call_id": "tz-call", "event_id": "TZ-1", "status": "RINGING",
                       "created_at": moment.isoformat()})
    assert datetime.fromisoformat(store.get_call("tz-call")["created_at"]) == moment  # type: ignore[index]
    assert len(store.list_calls(since=moment - timedelta(minutes=1))) == 1


def test_unacknowledged_filters(store: SqlStore) -> None:
    for name in ("E1", "E2", "E3"):
        store.upsert_event(make_event(name))
    store.acknowledge("E1", status="acknowledged", by="an")
    store.add_feedback("E3", label="true_fall")
    assert {e["event_id"] for e in store.list_events(acknowledged=False)} == {"E2", "E3"}
    assert {e["event_id"] for e in store.list_events(acknowledged=True)} == {"E1"}
    # nobody acknowledged OR reviewed E2: it is the only one escalation must keep chasing
    since = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    assert [e["event_id"] for e in store.list_unacknowledged(since_iso=since)] == ["E2"]
    assert store.list_unacknowledged(since_iso=(datetime.now(UTC) + timedelta(hours=1)).isoformat()) == []


def test_escalation_level_only_moves_up_and_logs_targets(store: SqlStore) -> None:
    store.upsert_event(make_event())
    store.set_escalation_level("FALL-1", 1, "primary")
    store.set_escalation_level("FALL-1", 2, "secondary")
    store.set_escalation_level("FALL-1", 1)  # a stale write must not lower or duplicate it
    assert store.get_event("FALL-1")["escalation_level"] == 2  # type: ignore[index]
    assert store.table_counts()["escalation_log"] == 2


def test_summary_counts(store: SqlStore) -> None:
    store.upsert_event(make_event("E1", inactive_seconds=2.0))
    store.upsert_event(make_event("E2", risk_level="LOW", state="RECOVERED", inactive_seconds=4.0,
                                  self_recovery=True))
    assert store.summary() == {
        "total_events": 2, "high_risk": 1, "recovered": 1, "false_alarms": 0,
        "average_inactive_seconds": 3.0,
    }
    empty = SQLiteEventStore(":memory:")
    assert empty.summary()["total_events"] == 0 and empty.summary()["average_inactive_seconds"] == 0.0


# ------------------------------------------------------------------------ samples


def test_samples_round_trip_ranges_and_idempotency(store: SqlStore) -> None:
    store.upsert_event(make_event())
    samples = [
        {"t_ms": t, "fall_probability": 0.1 * i, "smoothed_probability": 0.05 * i, "posture": "UPRIGHT",
         "activity": "WALKING", "activity_probability": 0.9, "pose_motion": 0.02 + i / 100,
         "risk_score": 5.0 * i, "state": "NORMAL", "pose_quality": 1.0,
         "sampled_at": datetime.now(UTC).isoformat()}
        for i, t in enumerate(range(0, 1000, 100))
    ]
    assert store.record_samples("FALL-1", samples) == 10
    assert store.record_samples("FALL-1", samples) == 10  # re-sending changes nothing
    assert store.table_counts()["event_samples"] == 10
    got = store.get_samples("FALL-1")
    assert [s["t_ms"] for s in got] == list(range(0, 1000, 100))
    assert got[3]["pose_motion"] == pytest.approx(0.05) and got[3]["activity"] == "WALKING"
    assert [s["t_ms"] for s in store.get_samples("FALL-1", from_ms=300, to_ms=500)] == [300, 400, 500]
    assert store.get_samples("NOPE") == []
    assert store.record_samples("FALL-1", [{"fall_probability": 1}]) == 0  # no t_ms: ignored


@pytest.mark.parametrize("backend", ["postgres"])
def test_postgres_enforces_relations_and_cascades(store: SqlStore, backend: str) -> None:
    if not is_postgres(store):
        pytest.skip("foreign keys are enforced on PostgreSQL only")
    store.upsert_event(make_event())
    store.record_samples("FALL-1", [{"t_ms": 1, "fall_probability": 0.5}])
    store.acknowledge("FALL-1", status="acknowledged")
    with pytest.raises(IntegrityError):
        store.upsert_call({"call_id": "c1", "event_id": "GHOST", "status": "RINGING",
                           "created_at": datetime.now(UTC).isoformat()})
    with pytest.raises(IntegrityError):
        store.record_samples("GHOST", [{"t_ms": 1}])
    with store.engine.begin() as connection:
        connection.execute(sa.text("DELETE FROM events WHERE event_id = 'FALL-1'"))
    counts = store.table_counts()
    assert counts["event_samples"] == 0 and counts["event_acknowledgements"] == 0  # ON DELETE CASCADE
    assert counts["cameras"] == 1  # reference data is kept


# ------------------------------------------------------------------------- calls


def test_calls_round_trip_and_stale_recovery(store: SqlStore) -> None:
    store.upsert_event(make_event())
    now = datetime.now(UTC)
    ringing = {"call_id": "c1", "event_id": "FALL-1", "status": "RINGING", "caller": "caregiver",
               "created_at": now.isoformat()}
    store.upsert_call(ringing)
    store.upsert_call({**ringing, "status": "ACTIVE", "answered_at": (now + timedelta(seconds=3)).isoformat(),
                       "media_connected": True})
    call = store.get_call("c1")
    assert call is not None and call["status"] == "ACTIVE" and call["media_connected"] is True
    assert store.list_calls(event_id="FALL-1")[0]["call_id"] == "c1"
    assert store.list_calls(event_id="OTHER") == []

    store.upsert_call({"call_id": "c2", "event_id": "FALL-1", "status": "ENDED",
                       "created_at": now.isoformat(), "duration_seconds": 12.0})
    closed = store.close_stale_calls(reason="server_restart", now_iso=(now + timedelta(seconds=63)).isoformat())
    assert closed == 1  # only the call that was still ACTIVE
    stale = store.get_call("c1")
    assert (stale["status"], stale["end_reason"], stale["duration_seconds"]) == ("FAILED", "server_restart", 60.0)  # type: ignore[index]
    assert store.get_call("c2")["status"] == "ENDED"  # type: ignore[index]
    with pytest.raises((IntegrityError, StatementError)):
        store.upsert_call({"call_id": "c3", "event_id": "FALL-1", "status": "BROKEN", "created_at": now.isoformat()})


# ---------------------------------------------------------------- misc behaviours


def test_ping_close_and_table_inventory(store: SqlStore) -> None:
    assert store.ping() is True
    assert set(store.table_counts()) == {table.name for table in TABLES}
    with store.engine.connect() as connection:
        version = connection.execute(sa.text("SELECT version FROM schema_migrations")).scalar_one()
    assert version == SCHEMA_VERSION


def test_concurrent_writers_do_not_corrupt_each_other(store: SqlStore) -> None:
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            for step in range(8):
                event_id = f"T{index}-{step}"
                store.upsert_event(make_event(event_id, timestamp_ms=index * 100 + step))
                store.acknowledge(event_id, status="acknowledged", by=f"w{index}")
                store.record_samples(event_id, [{"t_ms": step, "fall_probability": 0.5}])
        except BaseException as error:  # noqa: BLE001 - surfaced below
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert errors == []
    assert store.count_events() == 48 and store.count_events(acknowledged=True) == 48
    assert store.table_counts()["event_samples"] == 48


# ------------------------------------------------------- generated DDL and tooling


def test_checked_in_schema_sql_matches_the_python_schema() -> None:
    on_disk = Path("db/schema.sql").read_text(encoding="utf-8")
    assert on_disk == generate_schema_sql(), "run: fallguard db schema > db/schema.sql"


def test_generated_ddl_builds_a_working_database_with_views(postgres_url: str) -> None:
    schema = f"fg_ddl_{uuid.uuid4().hex[:8]}"
    admin = sa.create_engine(postgres_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
    try:
        engine = sa.create_engine(postgres_url, connect_args={"options": f"-csearch_path={schema}"})
        raw = engine.raw_connection()
        try:
            raw.autocommit = True
            raw.cursor().execute(Path("db/schema.sql").read_text(encoding="utf-8"))  # what Docker runs
        finally:
            raw.close()
        store = SqlStore(postgres_url, connect_args={"options": f"-csearch_path={schema}"})  # attaches to it
        store.upsert_event(make_event("V1"))
        store.upsert_event(make_event("V2", risk_level="LOW", state="RECOVERED"))
        store.acknowledge("V2", status="recovered")
        store.add_feedback("V1", label="false_alarm")
        with store.engine.connect() as connection:
            open_ids = connection.execute(sa.text("SELECT event_id FROM v_unacknowledged_events")).scalars().all()
            day = connection.execute(sa.text(
                "SELECT events, high_risk, unacknowledged, false_alarms FROM v_daily_summary")).one()
            comment = connection.execute(sa.text("SELECT obj_description('events'::regclass)")).scalar_one()
        assert open_ids == ["V1"] and tuple(day) == (2, 1, 1, 1)
        assert comment and "fall alert" in comment
        store.close()
        engine.dispose()
    finally:
        with admin.connect() as connection:
            connection.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_open_store_picks_the_backend_from_the_environment(tmp_path: Path, postgres_url: str) -> None:
    local = open_store(tmp_path, {})
    assert local.dialect == "sqlite" and (tmp_path / "fallguard.db").exists()
    local.close()
    remote = open_store(tmp_path, {"FALLGUARD_DATABASE_URL": postgres_url})
    assert remote.dialect == "postgresql" and remote.ping()
    remote.close()
    with pytest.raises(ValueError):
        SqlStore("mysql://nobody@localhost/x")


# ----------------------------------------------------------------- legacy databases


def build_legacy_db(path: Path) -> None:
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE events (
            event_id TEXT PRIMARY KEY, state TEXT NOT NULL, risk_level TEXT NOT NULL,
            timestamp_ms INTEGER NOT NULL, camera_id TEXT, person_id TEXT, source TEXT,
            fall_probability REAL NOT NULL DEFAULT 0, inactive_seconds REAL NOT NULL DEFAULT 0,
            self_recovery INTEGER NOT NULL DEFAULT 0, evidence_json TEXT NOT NULL DEFAULT '[]',
            metadata_json TEXT NOT NULL DEFAULT '{}', feedback_label TEXT, feedback_notes TEXT,
            feedback_reviewer TEXT, feedback_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            ack_status TEXT, ack_by TEXT, ack_at TEXT, escalation_level INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE calls (
            call_id TEXT PRIMARY KEY, event_id TEXT NOT NULL, status TEXT NOT NULL, caller TEXT,
            created_at TEXT NOT NULL, answered_at TEXT, ended_at TEXT, duration_seconds REAL,
            end_reason TEXT, media_connected INTEGER NOT NULL DEFAULT 0);
        INSERT INTO events VALUES ('OLD-1','CONFIRMED_FALL','HIGH',1500,'CAM-9','P-9','file:old.mp4',0.93,6.0,0,
            '["cũ"]','{"risk_score": 71.0, "snapshot_path": "old.jpg"}','false_alarm','ghi chú','binh',
            '2026-01-02T03:04:05+00:00','2026-01-01T00:00:00+00:00','2026-01-02T03:04:05+00:00',
            'false_alarm','binh','2026-01-02T03:04:05+00:00', 2);
        INSERT INTO events (event_id,state,risk_level,timestamp_ms,created_at,updated_at)
            VALUES ('OLD-2','RECOVERED','LOW',9,'2026-01-03T00:00:00+00:00','2026-01-03T00:00:00+00:00');
        INSERT INTO calls VALUES ('call-old','OLD-1','ENDED','caregiver','2026-01-01T01:00:00+00:00',
            '2026-01-01T01:00:05+00:00','2026-01-01T01:01:05+00:00',60.0,'hangup:home',1);
        """
    )
    connection.commit()
    connection.close()


def assert_legacy_data_arrived(store: SqlStore) -> None:
    old = store.get_event("OLD-1")
    assert old is not None
    assert old["created_at"].startswith("2026-01-01") and old["risk_score"] == 71.0
    assert old["evidence"] == ["cũ"] and old["camera_id"] == "CAM-9"
    assert old["feedback"]["label"] == "false_alarm" and old["feedback"]["reviewer"] == "binh"
    assert old["acknowledgement"]["status"] == "false_alarm" and old["escalation_level"] == 2
    assert store.get_event("OLD-2")["state"] == "RECOVERED"  # type: ignore[index]
    assert store.get_call("call-old")["duration_seconds"] == 60.0  # type: ignore[index]


def test_an_old_sqlite_file_is_upgraded_in_place_and_backed_up(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    build_legacy_db(path)
    upgraded = SQLiteEventStore(path)
    assert_legacy_data_arrived(upgraded)
    upgraded.close()

    again = SQLiteEventStore(path)  # opening twice must not import twice
    assert again.count_events() == 2 and again.table_counts()["event_feedback"] == 1
    again.close()
    names = {row[0] for row in sqlite3.connect(path).execute("SELECT name FROM sqlite_master")}
    assert {"events_legacy_v0", "calls_legacy_v0"} <= names  # the old data is kept as a backup


def test_cli_imports_a_legacy_file_into_the_target_database(tmp_path: Path, postgres_url: str) -> None:
    path = tmp_path / "legacy.db"
    build_legacy_db(path)
    schema = f"fg_cli_{uuid.uuid4().hex[:8]}"
    admin = sa.create_engine(postgres_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
    url = f"{postgres_url}{'&' if '?' in postgres_url else '?'}options=-csearch_path%3D{schema}"
    try:
        result = CliRunner().invoke(cli_app, ["db", "import-legacy", str(path), "--url", url])
        assert result.exit_code == 0, result.output
        assert "Imported 2 events and 1 calls" in result.output
        target = SqlStore(postgres_url, connect_args={"options": f"-csearch_path={schema}"})
        assert_legacy_data_arrived(target)
        target.close()
    finally:
        with admin.connect() as connection:
            connection.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_cli_status_init_and_schema_commands(tmp_path: Path) -> None:
    url = f"sqlite+pysqlite:///{(tmp_path / 'cli.db').as_posix()}"
    runner = CliRunner()
    init = runner.invoke(cli_app, ["db", "init", "--url", url])
    assert init.exit_code == 0 and "events" in init.output and f"v{SCHEMA_VERSION}" in init.output
    status = runner.invoke(cli_app, ["db", "status", "--url", url])
    assert status.exit_code == 0 and "Connected" in status.output
    schema = runner.invoke(cli_app, ["db", "schema"])
    assert schema.exit_code == 0 and "CREATE TABLE IF NOT EXISTS events" in schema.output
    missing = runner.invoke(cli_app, ["db", "status"], env={"FALLGUARD_DATABASE_URL": ""})
    assert missing.exit_code != 0  # a URL is required
    started = time.perf_counter()
    unreachable = runner.invoke(
        cli_app,
        ["db", "status", "--url", "postgresql+psycopg://x:y@127.0.0.1:1/none?connect_timeout=2"],
    )
    assert unreachable.exit_code != 0 and "Cannot reach" in unreachable.output
    assert time.perf_counter() - started < 20  # a dead database fails fast


def test_false_alarm_acknowledgement_updates_verdict_once(store: SqlStore) -> None:
    store.upsert_event(make_event("REVIEW-FALSE"))
    first = store.acknowledge("REVIEW-FALSE", status="false_alarm", by="Owner")
    assert first["feedback"]["label"] == "false_alarm"
    assert first["feedback"]["reviewer"] == "Owner"
    again = store.acknowledge("REVIEW-FALSE", status="acknowledged", by="Other")
    assert again["acknowledgement"]["status"] == "false_alarm"
    assert store.summary()["false_alarms"] == 1
    with store.engine.connect() as connection:
        count = connection.execute(
            sa.text("SELECT count(*) FROM event_feedback WHERE event_id = :id"),
            {"id": "REVIEW-FALSE"},
        ).scalar_one()
    assert count == 1


def test_checked_alert_is_not_a_true_fall_verdict(store: SqlStore) -> None:
    store.upsert_event(make_event("REVIEW-CHECKED"))
    store.acknowledge("REVIEW-CHECKED", status="acknowledged", by="Owner")
    again = store.acknowledge("REVIEW-CHECKED", status="false_alarm", by="Other")
    assert again["feedback"] is None
    assert store.summary()["false_alarms"] == 0


def test_false_alarm_acknowledgement_preserves_existing_feedback(store: SqlStore) -> None:
    store.upsert_event(make_event("REVIEW-EXISTING"))
    store.add_feedback("REVIEW-EXISTING", label="false_alarm", reviewer="Reviewer")
    stored = store.acknowledge("REVIEW-EXISTING", status="false_alarm", by="Owner")
    assert stored["feedback"]["reviewer"] == "Reviewer"
