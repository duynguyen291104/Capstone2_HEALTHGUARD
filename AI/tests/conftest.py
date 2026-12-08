"""Shared fixtures: a real PostgreSQL 16 for the database-backed tests."""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from fallguard.db import SQLiteEventStore, SqlStore

BACKENDS = ["sqlite-memory", "sqlite-file", "postgres"]


@pytest.fixture(autouse=True)
def _isolate_database_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer's FALLGUARD_DATABASE_URL must never redirect a test to a real database.

    Tests that need PostgreSQL pass the URL explicitly (``postgres_url``)."""

    monkeypatch.delenv("FALLGUARD_DATABASE_URL", raising=False)


@pytest.fixture(scope="session")
def postgres_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """URL of a PostgreSQL server: ``FALLGUARD_TEST_DATABASE_URL`` (e.g. the Docker container)
    or an embedded PostgreSQL 16 started with ``pgserver`` (no Docker needed)."""

    external = os.environ.get("FALLGUARD_TEST_DATABASE_URL", "").strip()
    if external:
        yield external
        return
    pgserver = pytest.importorskip("pgserver")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata"), cleanup_mode="stop")
    yield server.get_uri().replace("postgresql://", "postgresql+psycopg://", 1)
    server.cleanup()


@pytest.fixture
def make_store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Callable[[str], SqlStore]]:
    """Factory ``make_store(backend)``. PostgreSQL stores live in a throw-away schema."""

    created: list[SqlStore] = []
    cleanups: list[Callable[[], None]] = []

    def build(backend: str) -> SqlStore:
        if backend == "sqlite-memory":
            store: SqlStore = SQLiteEventStore(":memory:")
        elif backend == "sqlite-file":
            store = SQLiteEventStore(tmp_path / f"{uuid.uuid4().hex}.db")
        else:
            url = request.getfixturevalue("postgres_url")
            schema = f"fg_test_{uuid.uuid4().hex[:10]}"
            admin = sa.create_engine(url, isolation_level="AUTOCOMMIT")
            with admin.connect() as connection:
                connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
            store = SqlStore(url, connect_args={"options": f"-csearch_path={schema}"})

            def drop(admin: Any = admin, schema: str = schema) -> None:
                with admin.connect() as connection:
                    connection.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
                admin.dispose()

            cleanups.append(drop)
        created.append(store)
        return store

    yield build
    for store in created:
        store.close()
    for cleanup in cleanups:
        cleanup()
