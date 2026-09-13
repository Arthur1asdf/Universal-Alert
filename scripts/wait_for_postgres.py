from __future__ import annotations

import os
from pathlib import Path
import sys
import time

from dotenv import load_dotenv

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from job_bot.environment import database_url_for_environment



def main() -> None:
    load_dotenv()
    dsn = database_url_for_environment(required=True)
    timeout_seconds = float(os.getenv("POSTGRES_WAIT_TIMEOUT_SECONDS", "30"))
    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None

    while time.monotonic() < deadline:
        try:
            with psycopg.connect(dsn) as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT 1")
                    cursor.fetchone()
            print("Postgres is ready.")
            return
        except Exception as exc:  # pragma: no cover - transient readiness check
            last_error = exc
            time.sleep(1)

    raise SystemExit(f"Postgres did not become ready in time: {last_error}")


if __name__ == "__main__":
    main()
