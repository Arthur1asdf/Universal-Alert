from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import List, Optional

from dotenv import load_dotenv

from consolidated.categories import CATEGORIES
from job_bot.environment import database_url_for_environment, environment_value
from job_bot.models import AppConfig
from job_bot.utils.normalization import normalize_company_name
from job_bot.utils.notify import configured_alert_user_id

DEFAULT_COMPANY_BLACKLIST = ("dice",)


def _parse_environment(value: str | None) -> str:
    environment = (value or "unknown").strip().lower() or "unknown"
    return {"development": "dev"}.get(environment, environment)


def _parse_bool(value: Optional[str], default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_csv(value: Optional[str]) -> List[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def _workday_copy_settings() -> tuple[int | None, str, str]:
    # Personal settings deliberately apply to both environments. Only the
    # selected source consolidated channel follows normal BOT_ENV routing.
    channel = os.getenv("WORKDAY_COPY_CHANNEL_ID", "").strip()
    track = os.getenv("WORKDAY_COPY_TRACK", "internship").strip().casefold().replace("-", "_").replace(" ", "_")
    track = {"intern": "internship", "newgrad": "new_grad"}.get(track, track)
    thread = os.getenv("WORKDAY_COPY_THREAD", "swe").strip().casefold()
    if not channel:
        return None, track, thread
    if not channel.isascii() or not channel.isdigit() or int(channel) <= 0:
        raise ValueError("WORKDAY_COPY_CHANNEL_ID must be a positive Discord channel ID or blank")
    if track not in {"internship", "new_grad"}:
        raise ValueError("WORKDAY_COPY_TRACK must select intern/internship or new_grad")
    if thread not in CATEGORIES and not (thread.isascii() and thread.isdigit() and int(thread) > 0):
        raise ValueError("WORKDAY_COPY_THREAD must be a category key (for example swe) or a positive thread ID")
    return int(channel), track, thread


def load_config() -> AppConfig:
    load_dotenv(dotenv_path=Path(".env"), override=False)

    new_grad_channel_id = environment_value("DISCORD_NEW_GRAD_CHANNEL_ID")
    log_channel_id = environment_value("DISCORD_LOG_CHANNEL_ID")
    internship_alert_role_id = environment_value("DISCORD_INTERNSHIP_ALERT_ROLE_ID")
    new_grad_alert_role_id = environment_value("DISCORD_NEW_GRAD_ALERT_ROLE_ID")
    consolidated_internship_channel_id = environment_value("CONSOLIDATED_INTERNSHIP_CHANNEL_ID")
    consolidated_new_grad_channel_id = environment_value("CONSOLIDATED_NEW_GRAD_CHANNEL_ID")
    notification_channel_id = environment_value("DIRECT_NOTIFICATION_CHANNEL_ID")
    activity_log_channel_id = environment_value("DISCORD_ACTIVITY_LOG_CHANNEL_ID")
    if activity_log_channel_id and (
        not activity_log_channel_id.isascii() or not activity_log_channel_id.isdigit()
        or int(activity_log_channel_id) <= 0
    ):
        raise ValueError("DISCORD_ACTIVITY_LOG_CHANNEL_ID must be a positive Discord channel ID or blank")
    direct_scraper_intern_channel = environment_value("direct_scraper_intern_channel")
    # systemd EnvironmentFile rejects hyphens in variable names. Retain the
    # old dotenv name only when the canonical key is absent (blank disables).
    direct_scraper_new_grad_channel = environment_value(
        "direct_scraper_new_grad_channel", environment_value("direct_scraper_new-grad_channel")
    )
    enable_new_grad_source = _parse_bool(
        os.getenv("ENABLE_NEW_GRAD_SOURCE"),
        default=bool(new_grad_channel_id),
    )
    workday_channel, workday_track, workday_thread = _workday_copy_settings()

    config = AppConfig(
        bot_environment=_parse_environment(os.getenv("BOT_ENV")),
        discord_alert_user_id=int(configured_alert_user_id() or "0") or None,
        discord_token=environment_value("DISCORD_TOKEN", os.getenv("DISCORD_TOKEN", "")),
        discord_channel_id=int(environment_value(
            "DISCORD_INTERNSHIP_CHANNEL_ID", environment_value("DISCORD_CHANNEL_ID")
        ) or "0"),
        discord_new_grad_channel_id=int(new_grad_channel_id) if new_grad_channel_id else None,
        discord_log_channel_id=int(log_channel_id) or None if log_channel_id else None,
        discord_activity_log_channel_id=int(activity_log_channel_id) if activity_log_channel_id else None,
        schedule_timezone=os.getenv("SCHEDULE_TIMEZONE", "America/New_York"),
        database_url=database_url_for_environment(),
        sqlite_db_path=os.getenv("SQLITE_DB_PATH", "job_bot.db"),
        company_blacklist=sorted(
            {
                *(normalize_company_name(value) for value in DEFAULT_COMPANY_BLACKLIST),
                *(
                    normalize_company_name(value)
                    for value in _parse_csv(os.getenv("COMPANY_BLACKLIST"))
                ),
            }
        ),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        enable_new_grad_source=enable_new_grad_source,
        request_timeout_seconds=int(os.getenv("REQUEST_TIMEOUT_SECONDS", "20")),
        request_retries=int(os.getenv("REQUEST_RETRIES", "2")),
        source_concurrency=max(1, int(os.getenv("SOURCE_CONCURRENCY", "6"))),
        publish_delay_seconds=float(os.getenv("PUBLISH_DELAY_SECONDS", "1.0")),
        user_agent=os.getenv(
            "USER_AGENT",
            "cs-job-poster/2.0",
        ),
        company_seed_path=os.getenv("COMPANY_SEED_PATH", "data/company_watchlist_seed.csv"),
        # The collection tick, not any one feed's cadence. Feeds state their own
        # interval and are skipped on ticks they are not due for. The minute tick
        # matches Jobright's interval; repository feeds run every five minutes.
        poll_interval_seconds=max(30, int(os.getenv("POLL_INTERVAL_SECONDS", "60"))),
        recent_catchup_hours=max(0, int(os.getenv("RECENT_CATCHUP_HOURS", "48"))),
        digest_interval_seconds=max(900, int(os.getenv("DIGEST_INTERVAL_SECONDS", "14400"))),
        digest_hour_local=min(23, max(0, int(os.getenv("DIGEST_HOUR_LOCAL", "16")))),
        digest_timezone=os.getenv("DIGEST_TIMEZONE", "America/New_York"),
        company_source_poll_interval_seconds=max(
            300, int(os.getenv("COMPANY_SOURCE_POLL_INTERVAL_SECONDS", "3600"))
        ),
        discord_internship_alert_role_id=(
            int(internship_alert_role_id) if internship_alert_role_id else None
        ),
        discord_new_grad_alert_role_id=(
            int(new_grad_alert_role_id) if new_grad_alert_role_id else None
        ),
        consolidated_internship_channel_id=(
            int(consolidated_internship_channel_id)
            if consolidated_internship_channel_id
            else None
        ),
        consolidated_new_grad_channel_id=(
            int(consolidated_new_grad_channel_id) if consolidated_new_grad_channel_id else None
        ),
        discord_notification_channel_id=int(notification_channel_id) if notification_channel_id else None,
        direct_scraper_intern_channel=int(direct_scraper_intern_channel) if direct_scraper_intern_channel else None,
        direct_scraper_new_grad_channel=int(direct_scraper_new_grad_channel) if direct_scraper_new_grad_channel else None,
        workday_copy_channel_id=workday_channel,
        workday_copy_track=workday_track,
        workday_copy_thread=workday_thread,
    )

    return config


def configure_logging(level: str, environment: str = "unknown") -> None:
    # A custom label is literal text, not a logging-format placeholder.
    environment_label = _parse_environment(environment).replace("%", "%%")
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format=(
            f"%(asctime)s %(levelname)s [env={environment_label} "
            "pid=%(process)d] [%(name)s] %(message)s"
        ),
    )
