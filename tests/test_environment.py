from pathlib import Path
import logging
import runpy
import subprocess
from unittest.mock import AsyncMock, MagicMock

from alembic.config import Config
import pytest

from job_bot.config import load_config
from job_bot.environment import database_url_for_environment
from scripts import wait_for_postgres
from scripts import import_sqlite_to_postgres


DESTINATIONS = {
    "DISCORD_CHANNEL_ID": "discord_channel_id",
    "DISCORD_NEW_GRAD_CHANNEL_ID": "discord_new_grad_channel_id",
    "DISCORD_LOG_CHANNEL_ID": "discord_log_channel_id",
    "CONSOLIDATED_INTERNSHIP_CHANNEL_ID": "consolidated_internship_channel_id",
    "CONSOLIDATED_NEW_GRAD_CHANNEL_ID": "consolidated_new_grad_channel_id",
    "direct_scraper_intern_channel": "direct_scraper_intern_channel",
    "direct_scraper_new-grad_channel": "direct_scraper_new_grad_channel",
    "DISCORD_INTERNSHIP_ALERT_ROLE_ID": "discord_internship_alert_role_id",
    "DISCORD_NEW_GRAD_ALERT_ROLE_ID": "discord_new_grad_alert_role_id",
}
ALEMBIC_ENV = Path(__file__).resolve().parents[1] / "alembic/env.py"


@pytest.fixture(autouse=True)
def environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.delenv("BOT_ENV", raising=False)
    for key in [*DESTINATIONS, "DISCORD_INTERNSHIP_CHANNEL_ID", "DATABASE_URL", "DISCORD_TOKEN"]:
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(f"{key}_DEV", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://prod:secret@prod.example/jobbot")
    monkeypatch.setenv("DATABASE_URL_DEV", "postgresql://jobbot:jobbot@localhost:5433/jobbot")


@pytest.mark.parametrize("label, production", [
    ("prod", True), (" PROD ", True), ("arthur_dev", False),
    ("staging", False), ("production", False), ("", False), (None, False),
])
def test_only_prod_selects_production_destinations(monkeypatch, label, production):
    if label is not None:
        monkeypatch.setenv("BOT_ENV", label)
    for index, key in enumerate(DESTINATIONS, start=1):
        monkeypatch.setenv(key, str(100 + index))
        monkeypatch.setenv(f"{key}_DEV", str(200 + index))
    config = load_config()
    for index, attribute in enumerate(DESTINATIONS.values(), start=1):
        assert getattr(config, attribute) == (100 if production else 200) + index
    assert config.database_url == (
        "postgresql://prod:secret@prod.example/jobbot" if production
        else "postgresql://jobbot:jobbot@localhost:5433/jobbot"
    )


@pytest.mark.parametrize("label, suffix", [("prod", ""), ("arthur_dev", "_DEV")])
@pytest.mark.parametrize("value, expected", [("456", 456), ("", 0)])
def test_explicit_internship_channel_takes_precedence(monkeypatch, label, suffix, value, expected):
    monkeypatch.setenv("BOT_ENV", label)
    monkeypatch.setenv(f"DISCORD_CHANNEL_ID{suffix}", "123")
    monkeypatch.setenv(f"DISCORD_INTERNSHIP_CHANNEL_ID{suffix}", value)
    assert load_config().discord_channel_id == expected


def test_production_internship_channel_never_supplies_development(monkeypatch):
    monkeypatch.setenv("BOT_ENV", "arthur_dev")
    monkeypatch.setenv("DISCORD_INTERNSHIP_CHANNEL_ID", "123")
    assert load_config().discord_channel_id == 0


@pytest.mark.parametrize("dev_value", [None, ""])
def test_missing_dev_values_never_fall_back_to_production(monkeypatch, dev_value):
    monkeypatch.setenv("BOT_ENV", "arthur_dev")
    for key in DESTINATIONS:
        monkeypatch.setenv(key, "123")
        if dev_value is not None:
            monkeypatch.setenv(f"{key}_DEV", dev_value)
    monkeypatch.delenv("DATABASE_URL_DEV", raising=False)
    if dev_value is not None:
        monkeypatch.setenv("DATABASE_URL_DEV", dev_value)
    config = load_config()
    assert config.database_url == ""
    assert config.discord_channel_id == 0
    assert all(getattr(config, name) is None for name in list(DESTINATIONS.values())[1:])
    with pytest.raises(RuntimeError, match="DATABASE_URL_DEV is required"):
        database_url_for_environment(required=True)


def test_production_does_not_fall_back_to_dev_database(monkeypatch):
    monkeypatch.setenv("BOT_ENV", "prod")
    monkeypatch.delenv("DATABASE_URL")
    with pytest.raises(RuntimeError, match="DATABASE_URL is required"):
        database_url_for_environment(required=True)


def test_development_ignores_unfinished_production_settings(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://prod:placeholder@localhost:PORT/jobbot")
    for key in DESTINATIONS:
        monkeypatch.setenv(key, "not-configured-yet")
        monkeypatch.setenv(f"{key}_DEV", "222")
    config = load_config()
    assert config.discord_channel_id == 222
    assert config.database_url == "postgresql://jobbot:jobbot@localhost:5433/jobbot"


@pytest.mark.parametrize("dev_url", [
    "postgresql://jobbot:secret@localhost:5432/jobbot",
    "postgres://another:password@127.0.0.1/jobbot",
])
def test_development_rejects_the_production_database_target(monkeypatch, dev_url):
    monkeypatch.setenv("DATABASE_URL", "postgresql://jobbot:secret@localhost:5432/jobbot")
    monkeypatch.setenv("DATABASE_URL_DEV", dev_url)
    with pytest.raises(RuntimeError, match="must point to a different database"):
        load_config()


@pytest.mark.parametrize("bot_env, override, expected", [
    ("arthur_dev", None, "shared"), ("arthur_dev", "dev", "dev"),
    ("arthur_dev", "", ""), ("prod", "dev", "shared"),
])
def test_shared_token_allows_an_explicit_dev_override(monkeypatch, bot_env, override, expected):
    monkeypatch.setenv("BOT_ENV", bot_env)
    monkeypatch.setenv("DISCORD_TOKEN", "shared")
    if override is not None:
        monkeypatch.setenv("DISCORD_TOKEN_DEV", override)
    assert load_config().discord_token == expected


def test_readiness_script_connects_to_dev_database(monkeypatch):
    connect = MagicMock()
    monkeypatch.setattr(wait_for_postgres.psycopg, "connect", connect)
    wait_for_postgres.main()
    connect.assert_called_once_with("postgresql://jobbot:jobbot@localhost:5433/jobbot")


def test_import_script_initializes_and_connects_to_dev_database(monkeypatch, tmp_path):
    source = tmp_path / "empty.db"
    source.touch()
    monkeypatch.setenv("SQLITE_DB_PATH", str(source))
    initialize = AsyncMock()
    connect = MagicMock()
    monkeypatch.setattr(import_sqlite_to_postgres, "initialize_target", initialize)
    monkeypatch.setattr(import_sqlite_to_postgres.psycopg, "connect", connect)
    import_sqlite_to_postgres.main()
    url = "postgresql://jobbot:jobbot@localhost:5433/jobbot"
    assert initialize.await_count == 2
    assert initialize.await_args_list[0].args[0].endswith("/source.db")
    assert initialize.await_args_list[1].args == (url,)
    connect.assert_called_once_with(url)


@pytest.mark.parametrize("label, expected", [
    ("arthur_dev", "5433 jobbot job-bot-dev"),
    ("prod", "5432 production job-bot"),
])
def test_make_uses_matching_docker_settings(monkeypatch, tmp_path, label, expected):
    monkeypatch.delenv("DATABASE_URL_DEV")
    Path(".env").write_text(
        f"BOT_ENV={label}\nPOSTGRES_HOST_PORT=5432\n"
        "POSTGRES_DB=production\nCOMPOSE_PROJECT_NAME=job-bot\n"
    )
    makefile = ALEMBIC_ENV.parents[1] / "Makefile"
    result = subprocess.run(
        ["make", "-s", "-f", str(makefile), "-f", "-", "show-settings"],
        input="show-settings:\n\t@echo $(POSTGRES_HOST_PORT) $(POSTGRES_DB) $(COMPOSE_PROJECT_NAME)\n",
        text=True, capture_output=True, check=True,
    )
    assert result.stdout.strip() == expected


def test_migrations_use_the_same_dev_database(monkeypatch):
    captured = []
    logger = logging.getLogger("environment_migration_test")
    monkeypatch.setattr(logger, "disabled", False)
    class ConnectionIntercepted(Exception):
        pass
    def capture_url(url, **kwargs):
        captured.append(url)
        raise ConnectionIntercepted
    monkeypatch.setattr("alembic.context.config", Config(str(ALEMBIC_ENV.parents[1] / "alembic.ini")), raising=False)
    monkeypatch.setattr("alembic.context.is_offline_mode", lambda: False)
    monkeypatch.setattr("sqlalchemy.create_engine", capture_url)
    with pytest.raises(ConnectionIntercepted):
        runpy.run_path(str(ALEMBIC_ENV))
    assert captured == ["postgresql+psycopg://jobbot:jobbot@localhost:5433/jobbot"]
    assert not logger.disabled
