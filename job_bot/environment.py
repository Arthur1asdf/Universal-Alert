"""Select production or development destinations without crossing environments."""

from __future__ import annotations

import os
from urllib.parse import unquote, urlsplit


def environment_key(name: str) -> str:
    """Only BOT_ENV=prod selects unsuffixed deployment settings."""
    return name if os.getenv("BOT_ENV", "").strip().casefold() == "prod" else f"{name}_DEV"


def environment_value(name: str, default: str = "") -> str:
    return os.getenv(environment_key(name), default).strip()


def _database_target(url: str) -> tuple[str, int, str] | None:
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"postgres", "postgresql", "postgresql+psycopg"}:
            return None
        host = (parsed.hostname or "localhost").casefold()
        port = parsed.port or 5432
    except ValueError:
        # An unfinished URL for the inactive environment must not block startup.
        return None
    if host in {"localhost", "127.0.0.1", "::1"}:
        host = "localhost"
    return host, port, unquote(parsed.path.lstrip("/"))


def database_url_for_environment(*, required: bool = False) -> str:
    key = environment_key("DATABASE_URL")
    value = environment_value("DATABASE_URL")
    if required and not value:
        raise RuntimeError(f"{key} is required for the selected BOT_ENV")
    if value and key == "DATABASE_URL_DEV":
        production = os.getenv("DATABASE_URL", "").strip()
        target = _database_target(value)
        if production and (value == production or (target is not None and target == _database_target(production))):
            raise RuntimeError("DATABASE_URL_DEV must point to a different database than DATABASE_URL")
    return value
