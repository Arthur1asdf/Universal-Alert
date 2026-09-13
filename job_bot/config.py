from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from dotenv import load_dotenv

from job_bot.environment import database_url_for_environment, environment_value
from job_bot.models import AppConfig, SourceSettings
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


def _parse_int_csv(value: Optional[str], default: List[int]) -> List[int]:
    if not value:
        return default
    parsed: List[int] = []
    for item in value.split(","):
        token = item.strip()
        if not token:
            continue
        parsed.append(int(token))
    return parsed or default


def _load_yaml(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def _coerce_source_settings(name: str, payload: Dict[str, Any]) -> SourceSettings:
    data = dict(payload)
    return SourceSettings(
        name=name,
        source_type=data.pop("type"),
        enabled=bool(data.pop("enabled", True)),
        priority=int(data.pop("priority", 100)),
        track=str(data.pop("track", "internship")),
        experimental=bool(data.pop("experimental", False)),
        settings=data,
    )


def load_config() -> AppConfig:
    load_dotenv(dotenv_path=Path(".env"), override=False)

    source_config_path = os.getenv("SOURCE_CONFIG_PATH", "config/sources.yaml")
    yaml_payload = _load_yaml(Path(source_config_path))
    raw_sources = yaml_payload.get("sources", {})
    source_settings = {
        name: _coerce_source_settings(name, payload)
        for name, payload in raw_sources.items()
    }

    enabled_sources = _parse_csv(os.getenv("ENABLED_SOURCES"))
    new_grad_channel_id = environment_value("DISCORD_NEW_GRAD_CHANNEL_ID")
    log_channel_id = environment_value("DISCORD_LOG_CHANNEL_ID")
    internship_alert_role_id = environment_value("DISCORD_INTERNSHIP_ALERT_ROLE_ID")
    new_grad_alert_role_id = environment_value("DISCORD_NEW_GRAD_ALERT_ROLE_ID")
    outsource_internship_channel_id = environment_value("OUTSOURCE_INTERNSHIP_CHANNEL_ID")
    outsource_new_grad_channel_id = environment_value("OUTSOURCE_NEW_GRAD_CHANNEL_ID")
    enable_new_grad_source = _parse_bool(
        os.getenv("ENABLE_NEW_GRAD_SOURCE"),
        default=bool(new_grad_channel_id),
    )

    config = AppConfig(
        bot_environment=_parse_environment(os.getenv("BOT_ENV")),
        discord_alert_user_id=int(configured_alert_user_id() or "0") or None,
        discord_token=environment_value("DISCORD_TOKEN", os.getenv("DISCORD_TOKEN", "")),
        discord_channel_id=int(environment_value("DISCORD_CHANNEL_ID") or "0"),
        discord_new_grad_channel_id=int(new_grad_channel_id) if new_grad_channel_id else None,
        discord_log_channel_id=int(log_channel_id) or None if log_channel_id else None,
        scheduled_run_hours=_parse_int_csv(os.getenv("SCHEDULED_RUN_HOURS"), [12, 20]),
        schedule_timezone=os.getenv("SCHEDULE_TIMEZONE", "America/New_York"),
        database_url=database_url_for_environment(),
        sqlite_db_path=os.getenv("SQLITE_DB_PATH", "job_bot.db"),
        remote_only=_parse_bool(os.getenv("REMOTE_ONLY")),
        us_only=_parse_bool(os.getenv("US_ONLY")),
        include_coops=_parse_bool(os.getenv("INCLUDE_COOPS"), default=True),
        season_filter=_parse_csv(os.getenv("SEASON_FILTER")),
        company_blacklist=sorted(
            {
                *(normalize_company_name(value) for value in DEFAULT_COMPANY_BLACKLIST),
                *(
                    normalize_company_name(value)
                    for value in _parse_csv(os.getenv("COMPANY_BLACKLIST"))
                ),
            }
        ),
        keyword_allowlist=[value.lower() for value in _parse_csv(os.getenv("KEYWORD_ALLOWLIST"))],
        keyword_denylist=[value.lower() for value in _parse_csv(os.getenv("KEYWORD_DENYLIST"))],
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        enabled_sources=enabled_sources,
        source_config_path=source_config_path,
        enable_new_grad_source=enable_new_grad_source,
        request_timeout_seconds=int(os.getenv("REQUEST_TIMEOUT_SECONDS", "20")),
        request_retries=int(os.getenv("REQUEST_RETRIES", "2")),
        source_concurrency=max(1, int(os.getenv("SOURCE_CONCURRENCY", "6"))),
        publish_delay_seconds=float(os.getenv("PUBLISH_DELAY_SECONDS", "1.0")),
        max_job_age_hours=int(os.getenv("MAX_JOB_AGE_HOURS", "72")),
        user_agent=os.getenv(
            "USER_AGENT",
            "cs-job-poster/2.0",
        ),
        company_seed_path=os.getenv("COMPANY_SEED_PATH", "data/company_watchlist_seed.csv"),
        source_settings=source_settings,
        # The collection tick, not any one feed's cadence. Feeds state their own
        # interval and are skipped on ticks they are not due for. The minute tick
        # matches Jobright's interval; repository feeds run every five minutes.
        poll_interval_seconds=max(30, int(os.getenv("POLL_INTERVAL_SECONDS", "60"))),
        recent_catchup_hours=max(0, int(os.getenv("RECENT_CATCHUP_HOURS", "48"))),
        digest_interval_seconds=max(900, int(os.getenv("DIGEST_INTERVAL_SECONDS", "14400"))),
        digest_hour_local=min(23, max(0, int(os.getenv("DIGEST_HOUR_LOCAL", "16")))),
        digest_timezone=os.getenv("DIGEST_TIMEZONE", "America/New_York"),
        direct_ats_poll_interval_seconds=max(
            300, int(os.getenv("DIRECT_ATS_POLL_INTERVAL_SECONDS", "900"))
        ),
        company_source_poll_interval_seconds=max(
            300, int(os.getenv("COMPANY_SOURCE_POLL_INTERVAL_SECONDS", "3600"))
        ),
        discord_internship_alert_role_id=(
            int(internship_alert_role_id) if internship_alert_role_id else None
        ),
        discord_new_grad_alert_role_id=(
            int(new_grad_alert_role_id) if new_grad_alert_role_id else None
        ),
        outsource_internship_channel_id=(
            int(outsource_internship_channel_id)
            if outsource_internship_channel_id
            else None
        ),
        outsource_new_grad_channel_id=(
            int(outsource_new_grad_channel_id) if outsource_new_grad_channel_id else None
        ),
    )

    _apply_source_overrides(config)
    return config


def _apply_source_overrides(config: AppConfig) -> None:
    enabled_filter = set(config.enabled_sources)

    for name, settings in config.source_settings.items():
        if enabled_filter:
            settings.enabled = name in enabled_filter

        if settings.track == "new_grad" and (
            not config.enable_new_grad_source or config.discord_new_grad_channel_id is None
        ):
            settings.enabled = False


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
