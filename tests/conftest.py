from __future__ import annotations


import pytest

from job_bot.models import AppConfig


@pytest.fixture
def morganstanley_verification_date(monkeypatch):
    """Replay captured campus deadlines; individual tests can move the clock."""
    from datetime import datetime

    def set_date(year, month, day):
        class CheckedDate(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(year, month, day, 12, tzinfo=tz)
        monkeypatch.setattr('job_bot.company_sources.companies.morganstanley.datetime', CheckedDate)

    set_date(2026, 10, 16)
    return set_date

@pytest.fixture
def seed_html_failures():
    """Exercise adapter diagnostics after the two quiet HTML-failed polls."""
    from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY

    async def seed(database, source_key):
        source = COMPANY_SOURCE_REGISTRY[source_key]
        await database.record_source_run(
            source_name=source.source_id, track="company_api", status="html_warning",
            jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata={"consecutive_html_failures": 2, "html_failure_scope": source.source_url},
        )

    return seed


@pytest.fixture(autouse=True)
def isolate_company_request_pacing(monkeypatch):
    # Mock HTTP tests do not wait in real time; dedicated tests use a fake clock.
    from job_bot.company_sources.companies.tmobile import TMobileSource
    from job_bot.company_sources.companies.northropgrumman import NorthropGrummanSource
    from job_bot.company_sources.companies.verizon import VerizonSource
    from job_bot.company_sources.companies.walmart import WalmartSource
    from job_bot.company_sources.companies.axiomspace import AxiomSpaceSource
    from job_bot.company_sources.companies.blueorigin import BlueOriginSource
    from job_bot.company_sources.companies.qualcomm import QualcommSource
    from job_bot.company_sources.companies.boeing import BoeingSource
    monkeypatch.setattr(TMobileSource, 'request_interval_seconds', 0)
    monkeypatch.setattr(NorthropGrummanSource, 'request_interval_seconds', 0)
    monkeypatch.setattr(VerizonSource, 'request_interval_seconds', 0)
    monkeypatch.setattr(WalmartSource, 'request_interval_seconds', 0)
    monkeypatch.setattr(AxiomSpaceSource, 'request_interval_seconds', 0)
    monkeypatch.setattr(BlueOriginSource, 'request_interval_seconds', 0)
    monkeypatch.setattr(QualcommSource, 'request_interval_seconds', 0)
    monkeypatch.setattr(BoeingSource, 'request_interval_seconds', 0)


@pytest.fixture(autouse=True)
def isolate_jobright_credentials(monkeypatch):
    # Alembic loads .env during Postgres tests. Keep local credentials and webhook
    # destinations out of mocked HTTP tests, regardless of collection/test order.
    # Empty values also prevent load_dotenv(override=False) from restoring them.
    for key in (
        "JOBRIGHT_EMAIL", "JOBRIGHT_PASSWORD", "JOBRIGHT_SESSION_ID",
        "JOBRIGHT_EMAIL_DEV", "JOBRIGHT_PASSWORD_DEV", "JOBRIGHT_SESSION_ID_DEV",
        "JOBRIGHT_PROXY_FILE", "JOBRIGHT_PROXY_URLS",
        "JOBRIGHT_PROXY_USERNAME", "JOBRIGHT_PROXY_PASSWORD",
        "JOBRIGHT_STATUS_WEBHOOK_URL",
        "MICROSOFT_PROXY_FILE", "MICROSOFT_PROXY_URLS",
        "MICROSOFT_PROXY_USERNAME", "MICROSOFT_PROXY_PASSWORD",
        "LOCKHEED_PROXY_FILE", "LOCKHEED_PROXY_URLS", "LOCKHEED_PROXY_USERNAME", "LOCKHEED_PROXY_PASSWORD",
        "ABBOTT_PROXY_FILE", "ABBOTT_PROXY_URLS", "ABBOTT_PROXY_USERNAME", "ABBOTT_PROXY_PASSWORD",
        "EPIC_PROXY_FILE", "EPIC_PROXY_URLS", "EPIC_PROXY_USERNAME", "EPIC_PROXY_PASSWORD",
        "ROBINHOOD_PROXY_FILE", "ROBINHOOD_PROXY_URLS", "ROBINHOOD_PROXY_USERNAME", "ROBINHOOD_PROXY_PASSWORD",
        "HRT_PROXY_FILE", "HRT_PROXY_URLS", "HRT_PROXY_USERNAME", "HRT_PROXY_PASSWORD",
        "IBM_PROXY_FILE", "IBM_PROXY_URLS", "IBM_PROXY_USERNAME", "IBM_PROXY_PASSWORD",
        "RAMP_PROXY_FILE", "RAMP_PROXY_URLS", "RAMP_PROXY_USERNAME", "RAMP_PROXY_PASSWORD",
        "NETFLIX_PROXY_FILE", "NETFLIX_PROXY_URLS", "NETFLIX_PROXY_USERNAME", "NETFLIX_PROXY_PASSWORD",
        "NVIDIA_PROXY_FILE", "NVIDIA_PROXY_URLS", "NVIDIA_PROXY_USERNAME", "NVIDIA_PROXY_PASSWORD",
        "PINTEREST_PROXY_FILE", "PINTEREST_PROXY_URLS", "PINTEREST_PROXY_USERNAME", "PINTEREST_PROXY_PASSWORD",
        "direct_scraper_intern_channel", "direct_scraper_intern_channel_DEV",
        "direct_scraper_new-grad_channel", "direct_scraper_new-grad_channel_DEV",
        "WORKDAY_COPY_CHANNEL_ID",
    ):
        monkeypatch.setenv(key, "")
    for key in ("direct_scraper_new_grad_channel", "direct_scraper_new_grad_channel_DEV"):
        monkeypatch.delenv(key, raising=False)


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
