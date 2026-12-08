# FallGuard database

PostgreSQL 16 (Docker) or SQLite (default). One schema, defined in `src/fallguard/db/schema.py`.

| File | What it is |
| --- | --- |
| `schema.sql` | **Generated** DDL (tables, indexes, comments, views). Docker loads it on the first start. Do not edit; regenerate with `fallguard db schema > db/schema.sql` (a test fails if it drifts). |

Quick start (after Docker Desktop is installed and Windows has been rebooted once):

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\db_up.ps1
$env:FALLGUARD_DATABASE_URL = "postgresql+psycopg://fallguard:fallguard_dev_password@127.0.0.1:5432/fallguard"
fallguard db status
fallguard serve --config configs/risk_v1.yaml --open
```

* Browse the data: <http://127.0.0.1:8081> (Adminer, system *PostgreSQL*, server `db`).
* Demo data: `python scripts/seed_demo_data.py --url <url>` (the URL is mandatory on purpose).
* No Docker? `python scripts/dev_postgres.py` runs a real PostgreSQL 16 without it.
* Move an old `runtime/fallguard.db`: `fallguard db import-legacy runtime/fallguard.db --url <url>`.

Full design, ER diagram and verification: `docs/fallguard_ai_2/08_database_chat_vi.md`.
