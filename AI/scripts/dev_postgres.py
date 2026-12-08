r"""Run a throw-away PostgreSQL 16 WITHOUT Docker (embedded via the ``pgserver`` package).

Handy for development and for machines where Docker is not available. It prints a connection URL for
FALLGUARD_DATABASE_URL and keeps running until you press Ctrl+C. Data lives in --data (default
runtime/dev-postgres) and survives restarts.

    .venv\Scripts\python scripts\dev_postgres.py
"""

import argparse
import time
from pathlib import Path

import pgserver


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, default=Path("runtime/dev-postgres"))
    args = parser.parse_args()
    args.data.mkdir(parents=True, exist_ok=True)
    server = pgserver.get_server(args.data, cleanup_mode=None)
    url = server.get_uri().replace("postgresql://", "postgresql+psycopg://", 1)
    print(f"PostgreSQL 16 is running.\nFALLGUARD_DATABASE_URL={url}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        server.cleanup()


if __name__ == "__main__":
    main()
