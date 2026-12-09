"""Actual migration on an isolated SQLite file; PostgreSQL SQL rendering is offline."""

from contextlib import redirect_stdout
import io
from pathlib import Path
import sqlite3
import pytest

from alembic import command
from alembic.config import Config

from app.config import get_settings


def config():
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
    return cfg


@pytest.mark.parametrize(
    "starting", ["e6f162c4c514", "20261127_fall_evidence", "20261208_shared_telegram"]
)
def test_migration_upgrades_existing_data_without_destructive_recreation(
    tmp_path, monkeypatch, starting
):
    database = tmp_path / "migration-only.sqlite3"
    monkeypatch.setattr(
        get_settings(), "database_url", f"sqlite+aiosqlite:///{database.as_posix()}"
    )
    cfg = config()
    command.upgrade(cfg, starting)
    with sqlite3.connect(database) as db:
        db.execute(
            "INSERT INTO users(id,email,full_name,password_hash,is_active) VALUES (?,?,?,?,?)",
            ("0" * 32, "existing@example.com", "Existing owner", "unused", True),
        )
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT email FROM users").fetchone()[0] == "existing@example.com"
        assert db.execute("SELECT COUNT(*) FROM fallguard_deliveries").fetchone()[0] == 0
        assert "join_code_hash" in {row[1] for row in db.execute("PRAGMA table_info(care_groups)")}
        assert (
            db.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            == "20261209_group_ai_workspace"
        )
        assert "archived_at" in {row[1] for row in db.execute("PRAGMA table_info(medication_schedules)")}
        elder_column = next(row for row in db.execute("PRAGMA table_info(fallguard_deliveries)") if row[1] == "elder_id")
        assert elder_column[3] == 0  # Group alerts do not require a profile.


def test_postgres_migration_sql_contains_outbox_without_dropping_existing_tables(monkeypatch):
    monkeypatch.setattr(
        get_settings(), "database_url", "postgresql+asyncpg://fake:unused@localhost/fake"
    )
    output = io.StringIO()
    cfg = config()
    cfg.output_buffer = output
    with redirect_stdout(output):
        command.upgrade(cfg, "head", sql=True)
    sql = output.getvalue()
    assert "CREATE TABLE fallguard_deliveries" in sql
    assert "FOREIGN KEY(owner_user_id) REFERENCES users (id)" in sql
    assert "DROP TABLE" not in sql
