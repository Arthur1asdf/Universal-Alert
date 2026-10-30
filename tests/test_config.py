from pathlib import Path

import logging

import pytest

from job_bot.config import configure_logging, load_config
from job_bot.environment import database_url_for_environment


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    # These tests must never inherit the developer's destinations or credentials.
    import os
    for key in list(os.environ):
        if key.startswith(("DISCORD_", "DIRECT_NOTIFICATION_", "CONSOLIDATED_", "DATABASE_URL", "WORKDAY_COPY_")) or key == "JOBRIGHT_ALERT_USER_ID":
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BOT_ENV", "prod")


def test_dotenv_supplies_all_channel_and_digest_role_settings(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    expected = {
        "DISCORD_CHANNEL_ID": "111",
        "DISCORD_NEW_GRAD_CHANNEL_ID": "222",
        "DISCORD_LOG_CHANNEL_ID": "333",
        "DIRECT_NOTIFICATION_CHANNEL_ID": "777",
        "DISCORD_ALERT_USER_ID": "261567689770795009",
        "DISCORD_INTERNSHIP_ALERT_ROLE_ID": "555",
        "DISCORD_NEW_GRAD_ALERT_ROLE_ID": "666",
    }
    for key in expected:
        monkeypatch.delenv(key, raising=False)
    Path(".env").write_text("\n".join(f"{key}={value}" for key, value in expected.items()))
    config = load_config()
    assert config.channel_id_for_track("internship") == 111
    assert config.channel_id_for_track("new_grad") == 222
    assert config.discord_log_channel_id == 333
    assert config.discord_notification_channel_id == 777
    assert config.discord_alert_user_id == 261567689770795009
    assert config.alert_role_id_for_track("internship") == 555
    assert config.alert_role_id_for_track("new_grad") == 666


@pytest.mark.parametrize("current, expected", [
    (None, 424242424242424242), ("", None), ("@here", None),
    ("261567689770795009", 261567689770795009),
])
def test_alert_recipient_uses_new_setting_with_legacy_fallback(monkeypatch, tmp_path, current, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("JOBRIGHT_ALERT_USER_ID", "424242424242424242")
    if current is None:
        monkeypatch.delenv("DISCORD_ALERT_USER_ID", raising=False)
    else:
        monkeypatch.setenv("DISCORD_ALERT_USER_ID", current)
    assert load_config().discord_alert_user_id == expected


@pytest.mark.parametrize("raw, expected", [
    (None, "unknown"), ("", "unknown"), ("dev", "dev"), (" Production ", "production"),
    ("development", "dev"), ("prod", "prod"), ("staging", "staging"), ("test", "test"),
    ("arthur_dev", "arthur_dev"), (" Carlos_Dev ", "carlos_dev"),
    ("preview-123", "preview-123"), ("   ", "unknown"),
])
def test_environment_label_is_explicit(monkeypatch, tmp_path, raw, expected) -> None:
    monkeypatch.chdir(tmp_path)
    if raw is None:
        monkeypatch.delenv("BOT_ENV", raising=False)
    else:
        monkeypatch.setenv("BOT_ENV", raw)
    assert load_config().bot_environment == expected


@pytest.mark.parametrize("environment", ["prod", "arthur_dev", "preview%(custom)s"])
def test_application_log_format_identifies_environment_and_process(monkeypatch, environment) -> None:
    configured = {}
    monkeypatch.setattr(logging, "basicConfig", lambda **kwargs: configured.update(kwargs))
    configure_logging("INFO", environment)
    formatter = logging.Formatter(configured["format"])
    record = logging.LogRecord("FeedPipeline", logging.ERROR, __file__, 1, "feed failed", (), None)
    message = formatter.format(record)
    assert f"env={environment} pid={record.process}" in message
    assert "[FeedPipeline] feed failed" in message


def test_load_config_defaults_to_a_one_minute_collection_tick(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    Path("config").mkdir()
    for key in [
        "SCHEDULE_TIMEZONE",
        "DISCORD_TOKEN",
        "DISCORD_CHANNEL_ID",
        "DISCORD_NEW_GRAD_CHANNEL_ID",
        "ENABLE_NEW_GRAD_SOURCE",
        "DATABASE_URL",
        "SQLITE_DB_PATH",
        "POLL_INTERVAL_SECONDS",
        "DIGEST_INTERVAL_SECONDS",
        "DISCORD_INTERNSHIP_ALERT_ROLE_ID",
        "DISCORD_NEW_GRAD_ALERT_ROLE_ID",
        "CONSOLIDATED_INTERNSHIP_CHANNEL_ID",
        "CONSOLIDATED_NEW_GRAD_CHANNEL_ID",
        "COMPANY_SOURCE_POLL_INTERVAL_SECONDS",
    ]:
        monkeypatch.delenv(key, raising=False)

    config = load_config()

    assert config.schedule_timezone == "America/New_York"
    assert config.database_url == ""
    assert config.database_dsn == "job_bot.db"
    # The tick, not any feed's cadence: feeds are skipped on ticks they are not due
    # for, so this matches the fastest feed (Jobright) rather than the slowest.
    assert config.poll_interval_seconds == 60
    assert config.digest_interval_seconds == 14_400
    assert config.digest_hour_local == 16
    assert config.digest_timezone == "America/New_York"
    assert config.discord_internship_alert_role_id is None
    assert config.discord_new_grad_alert_role_id is None
    assert config.consolidated_internship_channel_id is None
    assert config.consolidated_new_grad_channel_id is None
    assert config.company_source_poll_interval_seconds == 3600
    assert config.company_blacklist == ["dice"]


@pytest.mark.parametrize("environment, production, development, expected", [
    ("prod", None, None, None),
    ("prod", None, "777", None),
    ("prod", "", "777", None),
    ("prod", "555", "777", 555),
    ("dev", "555", None, None),
    ("dev", "555", "", None),
    ("dev", "555", "777", 777),
    ("preview", None, "", None),
])
def test_notification_channel_is_environment_isolated(monkeypatch, tmp_path, environment, production, development, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BOT_ENV", environment)
    for key, value in (("DIRECT_NOTIFICATION_CHANNEL_ID", production), ("DIRECT_NOTIFICATION_CHANNEL_ID_DEV", development)):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    assert load_config().discord_notification_channel_id == expected


@pytest.mark.parametrize("environment, expected", [("prod", 555), ("dev", None), ("arthur_dev", None)])
def test_direct_notification_channel_dotenv_keeps_development_disabled(monkeypatch, tmp_path, environment, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    monkeypatch.setenv("BOT_ENV", environment)
    Path(".env").write_text(
        "DIRECT_NOTIFICATION_CHANNEL_ID=555\n"
        "# No development direct notification channel exists yet; leave blank.\n"
        "DIRECT_NOTIFICATION_CHANNEL_ID_DEV=\n"
    )
    assert load_config().discord_notification_channel_id == expected


@pytest.mark.parametrize("environment", ["prod", "dev"])
def test_old_discord_notification_names_are_not_fallbacks(monkeypatch, tmp_path, environment):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BOT_ENV", environment)
    monkeypatch.setenv("DISCORD_NOTIFICATION_CHANNEL_ID", "555")
    monkeypatch.setenv("DISCORD_NOTIFICATION_CHANNEL_ID_DEV", "777")
    assert load_config().discord_notification_channel_id is None


def test_poll_interval_has_safe_minimum(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    Path("config").mkdir()
    monkeypatch.setenv("POLL_INTERVAL_SECONDS", "5")

    config = load_config()

    assert config.poll_interval_seconds == 30


@pytest.mark.parametrize("environment, production, development, expected", [
    ("prod", None, None, None), ("prod", "", "777", None),
    ("prod", "1565432401398599680", "777", 1565432401398599680),
    ("dev", "1565432401398599680", None, None),
    ("dev", "1565432401398599680", "", None),
    ("dev", "1565432401398599680", "777", 777),
    ("preview", "1565432401398599680", None, None),
])
def test_activity_log_channel_is_environment_isolated(monkeypatch, tmp_path, environment, production, development, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BOT_ENV", environment)
    for key, value in (("DISCORD_ACTIVITY_LOG_CHANNEL_ID", production), ("DISCORD_ACTIVITY_LOG_CHANNEL_ID_DEV", development)):
        if value is not None:
            monkeypatch.setenv(key, value)
    assert load_config().discord_activity_log_channel_id == expected


@pytest.mark.parametrize("value", ["0", "-1", "abc", "１２３"])
def test_activity_log_channel_rejects_invalid_ids_without_echoing_values(monkeypatch, tmp_path, value):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DISCORD_ACTIVITY_LOG_CHANNEL_ID", value)
    with pytest.raises(ValueError, match="must be a positive Discord channel ID or blank"):
        load_config()


def test_digest_settings_support_role_pings_and_a_safe_minimum(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    Path("config").mkdir()
    monkeypatch.setenv("DIGEST_INTERVAL_SECONDS", "5")
    monkeypatch.setenv("DISCORD_INTERNSHIP_ALERT_ROLE_ID", "555")
    monkeypatch.setenv("DISCORD_NEW_GRAD_ALERT_ROLE_ID", "666")

    config = load_config()

    assert config.digest_interval_seconds == 900
    assert config.discord_internship_alert_role_id == 555
    assert config.discord_new_grad_alert_role_id == 666


def test_blank_digest_role_environment_values_disable_role_pings(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    Path("config").mkdir()
    monkeypatch.setenv("DISCORD_INTERNSHIP_ALERT_ROLE_ID", "")
    monkeypatch.setenv("DISCORD_NEW_GRAD_ALERT_ROLE_ID", "")

    config = load_config()

    assert config.discord_internship_alert_role_id is None
    assert config.discord_new_grad_alert_role_id is None


def test_consolidated_channel_environment_values_enable_per_track_copies(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("config").mkdir()
    monkeypatch.setenv("CONSOLIDATED_INTERNSHIP_CHANNEL_ID", "333")
    monkeypatch.setenv("CONSOLIDATED_NEW_GRAD_CHANNEL_ID", "444")

    config = load_config()

    assert config.consolidated_channel_id_for_track("internship") == 333
    assert config.consolidated_channel_id_for_track("new_grad") == 444


@pytest.mark.parametrize("environment,expected", [
    ("prod", (101, 102)), ("arthur_dev", (201, 202)),
])
def test_direct_scraper_channels_select_environment(monkeypatch, tmp_path, environment, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BOT_ENV", environment)
    for key in ("direct_scraper_intern_channel", "direct_scraper_new-grad_channel"):
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(f"{key}_DEV", raising=False)
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    Path(".env").write_text(
        "direct_scraper_intern_channel=101\n"
        "direct_scraper_new-grad_channel=102\n"
        "direct_scraper_intern_channel_DEV=201\n"
        "direct_scraper_new-grad_channel_DEV=202\n"
    )
    config = load_config()
    assert config.direct_scraper_channel_id_for_track("internship") == expected[0]
    assert config.direct_scraper_channel_id_for_track("new_grad") == expected[1]
    assert config.direct_scraper_channel_id_for_track("unknown") is None


def test_blank_direct_scraper_channel_disables_only_that_track(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("direct_scraper_intern_channel", "")
    monkeypatch.setenv("direct_scraper_new-grad_channel", "444")
    config = load_config()
    assert config.direct_scraper_channel_id_for_track("internship") is None
    assert config.direct_scraper_channel_id_for_track("new_grad") == 444


@pytest.mark.parametrize("environment,suffix", [("prod", ""), ("dev", "_DEV")])
@pytest.mark.parametrize("canonical,expected", [(None, 444), ("555", 555), ("", None)])
def test_systemd_safe_direct_channel_alias_precedence(monkeypatch, tmp_path, environment, suffix, canonical, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BOT_ENV", environment)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv(f"direct_scraper_new-grad_channel{suffix}", "444")
    if canonical is not None:
        monkeypatch.setenv(f"direct_scraper_new_grad_channel{suffix}", canonical)
    assert load_config().direct_scraper_new_grad_channel == expected


def test_company_source_poll_interval_has_safe_minimum(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    Path("config").mkdir()
    monkeypatch.setenv("COMPANY_SOURCE_POLL_INTERVAL_SECONDS", "5")

    assert load_config().company_source_poll_interval_seconds == 300


@pytest.mark.parametrize("environment,source", [("prod", 333), ("dev", 444), ("arthur_dev", 444)])
@pytest.mark.parametrize("track,expected", [("intern", "internship"), ("Internship", "internship"),
                                           ("new_grad", "new_grad"), ("New Grad", "new_grad")])
def test_personal_workday_settings_are_shared_but_source_follows_environment(
    monkeypatch, tmp_path, environment, source, track, expected,
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    monkeypatch.setenv("BOT_ENV", environment)
    Path(".env").write_text(
        f"WORKDAY_COPY_CHANNEL_ID=555\nWORKDAY_COPY_TRACK={track}\nWORKDAY_COPY_THREAD=SWE\n"
        "CONSOLIDATED_INTERNSHIP_CHANNEL_ID=333\nCONSOLIDATED_INTERNSHIP_CHANNEL_ID_DEV=444\n"
        "WORKDAY_COPY_CHANNEL_ID_DEV=999\nWORKDAY_COPY_TRACK_DEV=invalid\nWORKDAY_COPY_THREAD_DEV=invalid\n"
    )
    config = load_config()
    assert config.workday_copy_channel_id == 555
    assert config.workday_copy_track == expected
    assert config.workday_copy_thread == "swe"
    assert config.consolidated_channel_id_for_track("internship") == source


@pytest.mark.parametrize("channel", [None, "", "  "])
def test_blank_personal_destination_disables_workday_copies(monkeypatch, tmp_path, channel):
    monkeypatch.chdir(tmp_path)
    if channel is not None:
        monkeypatch.setenv("WORKDAY_COPY_CHANNEL_ID", channel)
    assert load_config().workday_copy_channel_id is None


@pytest.mark.parametrize("key,value", [("CHANNEL_ID", "-1"), ("CHANNEL_ID", "private-invalid"),
                                      ("TRACK", "both"), ("THREAD", "unknown"), ("THREAD", "0")])
def test_invalid_enabled_workday_settings_fail_without_echoing_values(monkeypatch, tmp_path, key, value):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WORKDAY_COPY_CHANNEL_ID", "555")
    monkeypatch.setenv(f"WORKDAY_COPY_{key}", value)
    with pytest.raises(ValueError, match=f"WORKDAY_COPY_{key}") as error:
        load_config()
    assert "private-invalid" not in str(error.value)


def test_personal_workday_exact_thread_id(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WORKDAY_COPY_CHANNEL_ID", "555")
    monkeypatch.setenv("WORKDAY_COPY_THREAD", "123456789012345678")
    assert load_config().workday_copy_thread == "123456789012345678"


def test_load_config_prefers_database_url_over_sqlite_path(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    Path("config").mkdir()
    monkeypatch.setenv("DATABASE_URL", "postgresql://jobs:secret@localhost:5432/jobbot")
    monkeypatch.setenv("SQLITE_DB_PATH", "ignored.db")

    config = load_config()

    assert config.database_url == "postgresql://jobs:secret@localhost:5432/jobbot"
    assert config.database_dsn == "postgresql://jobs:secret@localhost:5432/jobbot"
