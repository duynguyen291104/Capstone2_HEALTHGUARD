"""Relational storage: one schema, PostgreSQL in production and SQLite for local use and tests."""

from fallguard.db.schema import SCHEMA_VERSION, metadata
from fallguard.db.store import SQLiteEventStore, SqlStore, open_store

__all__ = ["SCHEMA_VERSION", "SQLiteEventStore", "SqlStore", "metadata", "open_store"]
