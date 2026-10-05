from __future__ import annotations


import pytest

from job_bot.models import AppConfig


@pytest.fixture(autouse=True)
def isolate_jobright_credentials(monkeypatch):
    # Alembic loads .env during Postgres tests. Keep local credentials and webhook
    # destinations out of mocked HTTP tests, regardless of collection/test order.
    # Empty values also prevent load_dotenv(override=False) from restoring them.
    for key in (
        "JOBRIGHT_EMAIL", "JOBRIGHT_PASSWORD", "JOBRIGHT_SESSION_ID",
        "JOBRIGHT_PROXY_FILE", "JOBRIGHT_PROXY_URLS",
        "JOBRIGHT_PROXY_USERNAME", "JOBRIGHT_PROXY_PASSWORD",
        "JOBRIGHT_STATUS_WEBHOOK_URL",
        "MICROSOFT_PROXY_FILE", "MICROSOFT_PROXY_URLS",
        "MICROSOFT_PROXY_USERNAME", "MICROSOFT_PROXY_PASSWORD",
        "IBM_PROXY_FILE", "IBM_PROXY_URLS", "IBM_PROXY_USERNAME", "IBM_PROXY_PASSWORD",
    ):
        monkeypatch.setenv(key, "")


@pytest.fixture
def config_factory(tmp_path):
    def _factory() -> AppConfig:
        return AppConfig(
            discord_token="token",
            discord_channel_id=111,
            discord_new_grad_channel_id=222,
            discord_log_channel_id=None,
            schedule_timezone="America/New_York",
            database_url="",
            sqlite_db_path=str(tmp_path / "job_bot.db"),
            company_blacklist=[],
            log_level="INFO",
            enable_new_grad_source=True,
            request_timeout_seconds=5,
            request_retries=0,
            source_concurrency=2,
            publish_delay_seconds=0.0,
            user_agent="test-agent",
            company_seed_path=str(tmp_path / "company_watchlist_seed.csv"),
            company_source_poll_interval_seconds=3600,
        )

    return _factory
