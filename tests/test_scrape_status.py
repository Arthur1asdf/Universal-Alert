import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import discord
import pytest

from job_bot.scrape_status import ScrapeStatusReporter, _next_run_in
from job_bot.github_feeds import FEEDS
from job_bot.scrape_diagnostics import ScrapeFailure, ScrapeSourceResult
from test_feed_publisher_mvp import FakeChannel, FakeClient as BaseFakeClient


class FakeLogChannel:
    def __init__(self) -> None:
        self.parent = FakeChannel([])

    @property
    def messages(self):
        return [
            payload
            for card in self.parent.messages if card.thread is not None and card.thread.name != "errors"
            for payload in zip(card.thread.contents, card.thread.sent, card.thread.allowed_mentions)
        ]


class FakeClient(BaseFakeClient):
    def __init__(self, channel_id: int, channel: FakeLogChannel) -> None:
        channel.parent.id = channel_id
        super().__init__({channel_id: channel.parent})


def test_multiple_long_explanations_fit_discord_embed_limits(config_factory):
    failures = [ScrapeFailure(
        source=f"source_{index}" + "x" * 200, stage="fetch", error_type="Error",
        message="raw diagnostic " * 500,
        summary="Readable reason. " * 50,
        explanation="First: [upstream](https://example.com) **title**\n" * 100,
    ) for index in range(6)]
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group="company_sources", elapsed_seconds=1, stats=None,
        failures=failures, failed=True,
    )
    assert len(embed) <= 6000
    assert len(embed.description) <= 4096
    assert all(len(field.value) <= 1024 for field in embed.fields)
    assert "raw diagnostic" not in str(embed.to_dict())
    assert "\\*\\*title\\*\\*" in embed.fields[0].value
    assert "1 more errors" in embed.description


@pytest.mark.asyncio
async def test_successful_scrape_sends_a_quiet_status_embed(config_factory) -> None:
    config = config_factory()
    config.discord_log_channel_id = 1492951491106046002
    channel = FakeLogChannel()
    reporter = ScrapeStatusReporter(config)
    reporter.bind_client(FakeClient(config.discord_log_channel_id, channel))  # type: ignore[arg-type]
    stats = SimpleNamespace(
        feeds_checked=12,
        observations=41,
        canonical_created=3,
        deliveries_queued=2,
        deliveries_sent=2,
        errors=[],
        source_errors=[],
    )

    message_id = await reporter.report(
        feed_group="core",
        elapsed_seconds=1.25,
        stats=stats,
    )

    assert message_id == 1000
    content, embed, allowed_mentions = channel.messages[0]
    assert content is None
    assert embed.title == "✅ [UNKNOWN] Core feeds scrape successful"
    assert embed.color == discord.Color.green()
    assert "without errors" in embed.description
    assert {field.name: field.value for field in embed.fields} == {
        "Run summary": "1.25s · 12 sources · 0 errors\n41 observations · 3 new · 0 dupes · 2 queued · 2 posted",
    }
    assert allowed_mentions.everyone is False
    assert allowed_mentions.users is False
    assert allowed_mentions.roles is False


@pytest.mark.asyncio
async def test_reported_source_error_includes_details_and_pings_configured_user(config_factory) -> None:
    config = config_factory()
    config.discord_alert_user_id = 261567689770795009
    config.discord_log_channel_id = 1492951491106046002
    channel = FakeLogChannel()
    reporter = ScrapeStatusReporter(config)
    reporter.bind_client(FakeClient(config.discord_log_channel_id, channel))  # type: ignore[arg-type]
    stats = SimpleNamespace(
        sources_checked=1,
        observations=0,
        canonical_created=0,
        deliveries_queued=0,
        deliveries_sent=0,
        errors=["ibm: careers endpoint returned HTTP 500"],
        source_errors=[],
    )

    await reporter.report(
        feed_group="company_sources",
        elapsed_seconds=4.5,
        stats=stats,
    )

    content, embed, allowed_mentions = channel.messages[0]
    assert content == "<@261567689770795009>"
    assert embed.title == "🚨 [UNKNOWN] IBM — Error"
    assert embed.color == discord.Color.red()
    assert embed.description == "**Why:** Server error (HTTP 500)."
    assert "careers endpoint returned HTTP 500" in embed.fields[0].value
    assert allowed_mentions.everyone is False
    assert [user.id for user in allowed_mentions.users] == [261567689770795009]
    assert allowed_mentions.roles is False


@pytest.mark.asyncio
async def test_company_failure_without_alert_recipient_disables_all_mentions(config_factory):
    config = config_factory()
    config.discord_log_channel_id = 333
    channel = FakeLogChannel()
    reporter = ScrapeStatusReporter(config)
    reporter.bind_client(FakeClient(333, channel))
    await reporter.report(
        feed_group="company_sources", elapsed_seconds=1,
        stats=SimpleNamespace(errors=["ibm: @here @everyone <@999999999999999999> HTTP 500"]),
    )
    content, embed, mentions = channel.messages[0]
    assert content is None
    assert embed.color == discord.Color.red()
    assert mentions.to_dict() == {"parse": []}


@pytest.mark.asyncio
async def test_unexpected_core_exception_pings_operator(config_factory) -> None:
    config = config_factory()
    config.discord_alert_user_id = 261567689770795009
    config.discord_log_channel_id = 1492951491106046002
    channel = FakeLogChannel()
    reporter = ScrapeStatusReporter(config)
    reporter.bind_client(FakeClient(config.discord_log_channel_id, channel))  # type: ignore[arg-type]

    await reporter.report(
        feed_group="core",
        elapsed_seconds=0.1,
        stats=None,
        unexpected_error=RuntimeError("database connection lost"),
    )

    content, embed, allowed_mentions = channel.messages[0]
    assert content == "<@261567689770795009>"
    assert [user.id for user in allowed_mentions.users] == [261567689770795009]
    assert "RuntimeError: database connection lost" in embed.fields[0].value
    assert embed.title == "🚨 [UNKNOWN] Core feeds pipeline — Error"
    assert embed.description == "**Why:** database connection lost"
    assert allowed_mentions.everyone is False


@pytest.mark.asyncio
async def test_jobright_only_failure_pings_operator(config_factory) -> None:
    config = config_factory()
    config.discord_alert_user_id = 261567689770795009
    config.discord_log_channel_id = 1492951491106046002
    channel = FakeLogChannel()
    reporter = ScrapeStatusReporter(config)
    reporter.bind_client(FakeClient(config.discord_log_channel_id, channel))  # type: ignore[arg-type]
    stats = SimpleNamespace(
        feeds_checked=12,
        observations=0,
        canonical_created=0,
        deliveries_queued=0,
        deliveries_sent=0,
        errors=["jobright_internships: HTTP 503"],
        source_errors=["jobright_internships: HTTP 503"],
    )

    await reporter.report(
        feed_group="core",
        elapsed_seconds=2.0,
        stats=stats,
    )

    content, embed, allowed_mentions = channel.messages[0]
    assert content == "<@261567689770795009>"
    assert [user.id for user in allowed_mentions.users] == [261567689770795009]
    assert embed.title == "🚨 [UNKNOWN] Jobright Internships — Error"
    assert embed.color == discord.Color.red()
    assert embed.description == "**Why:** Service unavailable (HTTP 503)."
    assert "jobright_internships" in embed.fields[0].value
    assert allowed_mentions.everyone is False


@pytest.mark.asyncio
async def test_mixed_core_feed_failures_ping_operator(config_factory) -> None:
    config = config_factory()
    config.discord_alert_user_id = 261567689770795009
    config.discord_log_channel_id = 1492951491106046002
    channel = FakeLogChannel()
    reporter = ScrapeStatusReporter(config)
    reporter.bind_client(FakeClient(config.discord_log_channel_id, channel))  # type: ignore[arg-type]
    stats = SimpleNamespace(
        feeds_checked=12,
        observations=0,
        canonical_created=0,
        deliveries_queued=0,
        deliveries_sent=0,
        errors=["jobright_new_grad: HTTP 503", "simplify_internships: HTTP 500"],
        source_errors=[],
    )

    await reporter.report(
        feed_group="core",
        elapsed_seconds=2.0,
        stats=stats,
    )

    content, embed, allowed_mentions = channel.messages[0]
    assert content == "<@261567689770795009>"
    assert [user.id for user in allowed_mentions.users] == [261567689770795009]
    assert embed.title == "🚨 [UNKNOWN] 2 failures — Error"
    assert "**Jobright New Grad**\n**Why:** Service unavailable (HTTP 503)." in embed.description
    assert "**Simplify Internships**\n**Why:** Server error (HTTP 500)." in embed.description
    assert allowed_mentions.everyone is False


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ["dev", "prod", "arthur_dev"])
async def test_status_identifies_environment_source_stage_and_process(
    config_factory, caplog, environment
) -> None:
    config = config_factory()
    config.bot_environment = environment
    config.discord_log_channel_id = 123
    channel = FakeLogChannel()
    reporter = ScrapeStatusReporter(config)
    reporter.bind_client(FakeClient(123, channel))
    failure = ScrapeFailure(
        source="jobright_internships", stage="fetch feed", error_type="TimeoutError",
        message="request timed out", location="job_bot/github_feeds.py:100 in fetch",
    )
    stats = SimpleNamespace(
        errors=["jobright_internships: request timed out"],
        source_errors=["jobright_internships: request timed out"],
        failure_details=[failure],
    )
    with caplog.at_level(logging.INFO):
        await reporter.report(feed_group="core", elapsed_seconds=1, stats=stats)

    content, embed, _ = channel.messages[0]
    assert f"[{environment.upper()}]" in embed.title
    assert embed.title == f"🚨 [{environment.upper()}] Jobright Internships — Error"
    assert embed.description == "**Why:** The request timed out."
    assert "jobright_internships" in embed.fields[0].value
    assert "fetch feed" in embed.fields[0].value
    assert "TimeoutError: request timed out" in embed.fields[0].value
    assert failure.location.encode() in channel.parent.messages[0].thread.files[-1]
    assert reporter.instance in embed.footer.text
    assert "1 error\n" in embed.fields[-1].value
    assert content is None
    assert f"environment={environment}" in caplog.text
    assert "failed=True alert=True errors=1" in caplog.text


@pytest.mark.asyncio
async def test_large_errors_fit_discord_limits_and_report_omissions(config_factory) -> None:
    config = config_factory()
    config.discord_log_channel_id = 123
    channel = FakeLogChannel()
    reporter = ScrapeStatusReporter(config)
    reporter.bind_client(FakeClient(123, channel))
    stats = SimpleNamespace(errors=[f"source_{i}: " + "x" * 5000 for i in range(12)])

    await reporter.report(feed_group="company_sources", elapsed_seconds=1, stats=stats)

    _, embed, _ = channel.messages[0]
    assert len(embed) <= 6000
    assert len(embed.description) <= 4096
    assert "Source 0" in embed.description and "Source 4" in embed.description
    assert "+ 7 more errors" in embed.description
    assert "12 errors" in channel.messages[-1][1].fields[0].value
    thread = await reporter.log_threads.thread_for("company_sources")
    detail = thread.files[0].decode("utf-8")
    for i in range(12):
        assert f"source_{i}" in detail
    assert "x" * 5000 in detail


@pytest.mark.asyncio
async def test_baseline_failure_names_database_and_explains_impact(config_factory):
    config = config_factory()
    config.bot_environment = "dev"
    config.discord_log_channel_id = 123
    channel = FakeLogChannel()
    reporter = ScrapeStatusReporter(config)
    reporter.bind_client(FakeClient(123, channel))
    error = RuntimeError("the connection is closed")
    error.scrape_failure = ScrapeFailure(
        source=None, stage="database baseline check", error_type="OperationalError",
        message=str(error), location="job_bot/feed_pipeline.py:153 in run",
    )
    await reporter.report(feed_group="core", elapsed_seconds=0.01, stats=None, unexpected_error=error)

    _, embed, _ = channel.messages[0]
    assert embed.title == "🚨 [DEV] Database — Error"
    assert embed.description == "**Why:** The database connection is closed.\nStopped before any scrapers ran."
    assert "OperationalError: the connection is closed" in embed.fields[0].value
    assert "0 sources" in embed.fields[-1].value


def test_same_reason_on_two_sources_keeps_both_scraper_names(config_factory):
    reporter = ScrapeStatusReporter(config_factory())
    stats = SimpleNamespace(
        failure_details=[ScrapeFailure(source="jobright_internships", stage="fetch feed", error_type="RuntimeError", message="HTTP 503")],
        errors=["jobright_internships: HTTP 503", "simplify_internships: HTTP 503"],
    )
    failures = reporter._failures(stats, None)
    assert len(failures) == 2
    embed = reporter._build_embed(feed_group="core", elapsed_seconds=1, stats=stats, failures=failures, failed=False)
    assert "Jobright Internships" in embed.description
    assert "Simplify Internships" in embed.description


def test_long_structured_failures_fit_discord_limits(config_factory):
    config = config_factory()
    config.bot_environment = "a_very_long_custom_environment_name_" * 20
    reporter = ScrapeStatusReporter(config)
    failures = [ScrapeFailure(
        source=f"company_{i}_" + "*" * 1000, stage="*" * 1000, error_type="ValueError",
        message="*" * 5000, location="long/path/" * 1000,
    ) for i in range(12)]
    embed = reporter._build_embed(feed_group="company_sources", elapsed_seconds=1, stats=None, failures=failures, failed=True)
    assert len(embed) <= 6000
    assert len(embed.title) <= 256
    assert len(embed.description) <= 4096
    assert all(len(field.name) <= 256 and len(field.value) <= 1024 for field in embed.fields)


def test_each_core_feed_has_its_own_field_and_run_summary_stays_separate(config_factory):
    sources = [ScrapeSourceResult(
        source_id=feed.source_id, label=feed.scrape_label,
        status="fetched" if feed.source_id.startswith("jobright") else "skipped",
        observations=15 if feed.source_id.startswith("jobright") else 0,
    ) for feed in FEEDS]
    stats = SimpleNamespace(feeds_checked=12, source_results=sources, observations=30)
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group="core", elapsed_seconds=3, stats=stats, failures=[], failed=False,
    )
    source_fields = embed.fields[:-1]
    roster = "\n".join(f"{field.name}\n{field.value}" for field in source_fields)
    assert len(sources) == 12
    assert len(source_fields) == 12
    assert len({source.label for source in sources}) == 12
    for source in sources:
        icon = "✅" if source.status == "fetched" else "⏭️"
        field = next(field for field in source_fields if field.name == f"{icon} {source.label}:")
        assert field.value.startswith("\u200b" + "\u00a0" * 7 + "— ")
        assert "\n" not in field.value
    assert "Simplify · Off-season internships" in roster
    assert "Internship Engine · JSON feed" in roster
    assert "Internship Engine · README list" in roster
    assert roster.count("fetched · 15 jobs read") == 2
    assert roster.count("skipped: not due") == 10
    assert "12 configured sources" in embed.fields[-1].value
    assert "IBM" not in roster
    assert all(field.name != "New jobs found" for field in embed.fields)
    assert all(field.name not in {"Sources this cycle", "Sources (continued)", "\u200b"} for field in embed.fields)
    assert embed.fields[-1].name == "Run summary"
    assert sum(field.name == "Run summary" for field in embed.fields) == 1
    assert len(embed) <= 6000
    assert all(len(field.value) <= 1024 and not field.inline for field in embed.fields)


def test_source_rows_distinguish_unchanged_failed_and_not_run(config_factory):
    sources = [
        ScrapeSourceResult("same", "Unchanged feed", "unchanged"),
        ScrapeSourceResult("pending", "Pending feed"),
        ScrapeSourceResult("broken", "Broken feed", "fetched", observations=5),
        ScrapeSourceResult("company_api_ibm", "IBM", "fetched", observations=45),
    ]
    failures = [ScrapeFailure("broken", "ingest observations", "ValueError", "invalid row")]
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group="core", elapsed_seconds=3,
        stats=SimpleNamespace(source_results=sources), failures=failures, failed=False,
    )
    assert "Observed: ValueError: invalid row" in embed.fields[0].value
    source_fields = embed.fields[1:-1]
    assert [field.name for field in source_fields] == [
        "❌ Broken feed:", "✅ IBM:", "↔️ Unchanged feed:", "⏹️ Pending feed:",
    ]
    assert "— failed: see error details" in source_fields[0].value
    assert "— fetched · 45 jobs read" in source_fields[1].value
    assert "— checked, unchanged" in source_fields[2].value
    assert "— not run" in source_fields[3].value


def test_company_failure_matches_qualified_source_id(config_factory):
    embeds = ScrapeStatusReporter(config_factory())._build_embeds(
        feed_group="company_sources", elapsed_seconds=3,
        stats=SimpleNamespace(source_results=[ScrapeSourceResult("company_api_ibm", "IBM", "fetched")]),
        failures=[ScrapeFailure("ibm (company_api_ibm)", "record source success", "RuntimeError", "database closed")],
        failed=True,
    )
    assert embeds[1].fields[0].name == "❌ IBM:"
    assert "— failed: see error details" in embeds[1].fields[0].value


@pytest.mark.parametrize("with_failures", [False, True])
@pytest.mark.parametrize("with_warnings", [False, True])
def test_long_roster_and_errors_fit_discord_limits_and_report_omissions(config_factory, with_failures, with_warnings):
    sources = [ScrapeSourceResult(
        f"source_{i}", "long * source name " * 100 if with_failures else f"Source {i}", "fetched", new_jobs=1,
        provider_label=f"provider_{i}_" + "*" * 1000, duplicates=123,
    ) for i in range(200)]
    failures = [ScrapeFailure(
        source=f"source_{i}" + "*" * 1000, stage="*" * 1000,
        error_type="ValueError", message="*" * 5000, location="long/path/" * 1000,
    ) for i in range(12)] if with_failures else []
    warnings = [ScrapeFailure(
        source="AsyncHttpClient", stage="HTTP retry recovered", error_type="WARNING",
        message="Request succeeded after retrying " + "*" * 5000,
    ) for _ in range(20)] if with_warnings else []
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group="core", elapsed_seconds=1,
        stats=SimpleNamespace(source_results=sources, warning_details=warnings), failures=failures, failed=False,
    )
    assert len(embed) <= 6000
    assert len(embed.fields) <= 25
    assert all(len(field.name) <= 256 and len(field.value) <= 1024 for field in embed.fields)
    notice = embed.fields[-2]
    assert notice.name == "Additional sources"
    shown_sources = sum(field.name.startswith("✅ ") for field in embed.fields)
    assert notice.value == f"+ {200 - shown_sources} more sources; see application logs."
    if not with_failures:
        assert len(embed.fields) == 25
    assert "more sources; see application logs" in "\n".join(field.value for field in embed.fields)
    assert "200 configured sources" in embed.fields[-1].value
    summary = embed.fields[-1]
    assert summary.name == "Run summary"
    assert "**1 new** · **123 dupes**" in summary.value
    assert "more sources; see application logs" in summary.value
    if with_warnings:
        details = next(field.value for field in embed.fields if field.name == "Recovered HTTP retries")
        assert "17 more recovered requests" in details
        assert "20 warnings" in summary.value


@pytest.mark.asyncio
async def test_recovered_request_warning_does_not_hide_a_separate_failure(config_factory):
    config = config_factory()
    config.discord_log_channel_id = 333
    config.discord_alert_user_id = 123
    channel = FakeLogChannel()
    reporter = ScrapeStatusReporter(config)
    reporter.bind_client(FakeClient(333, channel))
    stats = SimpleNamespace(
        warning_details=[ScrapeFailure(
            "AsyncHttpClient", "HTTP retry recovered", "WARNING", "Microsoft request recovered",
        )],
        failure_details=[ScrapeFailure("ibm", "fetch", "RuntimeError", "HTTP 503")],
    )
    await reporter.report(feed_group="company_sources", elapsed_seconds=1, stats=stats)
    content, embed, allowed_mentions = channel.messages[0]
    assert content == "<@123>"
    assert embed.color == discord.Color.red()
    assert "IBM — Error" in embed.title
    assert "1 error · 1 warning" in channel.messages[-1][1].fields[0].value
    assert any("Microsoft request recovered" in field.value for field in embed.fields)
    assert allowed_mentions.to_dict() == {"parse": [], "users": [123]}


@pytest.mark.asyncio
async def test_new_jobs_and_dupes_are_grouped_by_provider_only_in_run_summary(config_factory):
    config = config_factory()
    config.discord_log_channel_id = 123
    channel = FakeLogChannel()
    reporter = ScrapeStatusReporter(config)
    reporter.bind_client(FakeClient(123, channel))
    stats = SimpleNamespace(
        observations=1120, canonical_created=13, duplicates=1106,
        source_results=[
            ScrapeSourceResult("jobright_internships", "Jobright · Internships", "fetched", 15,
                               new_jobs=10, provider_label="Jobright", duplicates=4),
            ScrapeSourceResult("jobright_new_grad", "Jobright · New grads", "fetched", 5,
                               new_jobs=2, provider_label="Jobright", duplicates=3),
            ScrapeSourceResult("simplify_internships", "Simplify · Internships", "fetched", 1100,
                               new_jobs=1, provider_label="Simplify", duplicates=1099),
        ],
    )
    await reporter.report(feed_group="core", elapsed_seconds=3, stats=stats)
    content, embed, mentions = channel.messages[0]
    assert content is None and not mentions.everyone
    assert all(field.name != "New jobs found" for field in embed.fields)
    summary = embed.fields[-1]
    assert summary.name == "Run summary"
    assert summary.value.endswith("**Jobright:** **12 new** · **7 dupes**\n**Simplify:** **1 new** · **1099 dupes**")
    assert "13 new · 1106 dupes" in summary.value
    roster = "\n".join(field.value for field in embed.fields[:-1])
    for observations in (15, 5, 1100):
        assert f"fetched · {observations} jobs read · next run in:" in roster
    assert " new**" not in roster and "dupes" not in roster


def test_new_jobs_and_dupes_remain_visible_when_a_company_source_partially_fails(config_factory):
    failure = ScrapeFailure("ibm (company_api_ibm)", "record source success", "RuntimeError", "database write failed")
    stats = SimpleNamespace(canonical_created=2, duplicates=40, source_results=[
        ScrapeSourceResult("company_api_ibm", "IBM", "failed", 45, new_jobs=2, duplicates=40),
    ])
    embeds = ScrapeStatusReporter(config_factory())._build_embeds(
        feed_group="company_sources", elapsed_seconds=3, stats=stats, failures=[failure], failed=True,
    )
    assert embeds[0].fields[0].name == "What happened"
    assert "Observed: RuntimeError: database write failed" in embeds[0].fields[0].value
    assert "failed: see error details · next run in:" in embeds[1].fields[0].value
    assert embeds[2].title.endswith("Run summary")
    assert "**IBM:** **2 new** · **40 dupes**" in embeds[2].fields[-1].value


@pytest.mark.parametrize("ibm_duplicates", [0, 49])
@pytest.mark.parametrize("microsoft_status", ["fetched", "degraded", "failed"])
def test_company_summary_includes_zero_count_sources(config_factory, ibm_duplicates, microsoft_status):
    stats = SimpleNamespace(observations=54, duplicates=ibm_duplicates, source_results=[
        ScrapeSourceResult("company_api_ibm", "IBM", "fetched", observations=49, duplicates=ibm_duplicates),
        ScrapeSourceResult("company_api_microsoft", "Microsoft", microsoft_status, observations=5),
    ])
    embeds = ScrapeStatusReporter(config_factory())._build_embeds(
        feed_group="company_sources", elapsed_seconds=2, stats=stats, failures=[], failed=False,
    )
    summary = embeds[2].fields[-1].value
    assert f"**IBM:** **0 new** · **{ibm_duplicates} dupes**" in summary
    assert "**Microsoft:** **0 new** · **0 dupes**" in summary


@pytest.mark.parametrize(("duplicates", "label"), [(1, "dupe"), (12, "dupes")])
def test_dupe_only_runs_show_counts_without_counting_skipped_or_unchanged_sources(config_factory, duplicates, label):
    stats = SimpleNamespace(duplicates=duplicates, source_results=[
        ScrapeSourceResult("jobright_internships", "Jobright · Internships", "fetched",
                           observations=duplicates, provider_label="Jobright", duplicates=duplicates),
        ScrapeSourceResult("simplify_internships", "Simplify · Internships", "skipped"),
        ScrapeSourceResult("speedy_internships", "SpeedyApply · Internships", "unchanged"),
    ])
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group="core", elapsed_seconds=3, stats=stats, failures=[], failed=False,
    )
    summary = embed.fields[-1]
    assert summary.name == "Run summary"
    assert summary.value.endswith(f"**Jobright:** **0 new** · **{duplicates} {label}**")
    assert "Simplify" not in summary.value and "SpeedyApply" not in summary.value


@pytest.mark.parametrize(("due_in", "elapsed", "interval", "expected"), [
    (147, 3, 60, "2m 57s"),  # Due between ticks: wait for the next actual poll.
    (30, 3, 60, "57s"),
    (57, 3, 60, "57s"),
    (58, 3, 60, "1m 57s"),
    (-10, 3, 60, "57s"),  # Due already, but the loop is still sleeping.
    (30, 90, 60, "1m 1s"),  # A run longer than the poll interval.
    (0, 4.4, 3600, "59m 56s"),
    (None, 3, 60, "unknown"),
])
def test_next_run_countdown_respects_poll_ticks(due_in, elapsed, interval, expected):
    now = datetime(2026, 9, 7, 12, 22, 3, tzinfo=UTC)
    due_at = now + timedelta(seconds=due_in) if due_in is not None else None
    assert _next_run_in(
        due_at, now=now, elapsed_seconds=elapsed, poll_interval_seconds=interval,
    ) == expected


def test_source_rows_show_remaining_wait_at_log_time(config_factory):
    config = config_factory()
    config.poll_interval_seconds = 60
    now = datetime(2026, 9, 7, 12, 22, 3, tzinfo=UTC)
    stats = SimpleNamespace(source_results=[
        ScrapeSourceResult("simplify_internships", "Simplify · Internships", "skipped",
                           next_due_at=now + timedelta(seconds=147)),
        ScrapeSourceResult("jobright_internships", "Jobright · Internships", "fetched", 15,
                           next_due_at=now + timedelta(seconds=30)),
    ])
    with patch("job_bot.scrape_status.datetime") as clock:
        clock.now.return_value = now
        embed = ScrapeStatusReporter(config)._build_embed(
            feed_group="core", elapsed_seconds=3, stats=stats, failures=[], failed=False,
        )
    fields = {field.name: field.value for field in embed.fields}
    assert fields["⏭️ Simplify · Internships:"] == "\u200b" + "\u00a0" * 7 + "— skipped: not due · next run in: **2m 57s**"
    assert fields["✅ Jobright · Internships:"] == "\u200b" + "\u00a0" * 7 + "— fetched · 15 jobs read · next run in: **57s**"


def test_company_countdown_uses_the_running_pollers_interval(config_factory):
    # The interval passed by the runtime takes priority over configuration defaults.
    stats = SimpleNamespace(source_results=[ScrapeSourceResult("company_api_ibm", "IBM", "fetched", 45)])
    embeds = ScrapeStatusReporter(config_factory())._build_embeds(
        feed_group="company_sources", elapsed_seconds=5, stats=stats,
        failures=[], failed=False, poll_interval_seconds=1800,
    )
    assert "next run in: **29m 55s**" in embeds[1].fields[0].value


@pytest.mark.asyncio
@pytest.mark.parametrize('failed', [False, True])
async def test_company_new_titles_are_visible_and_full_list_attached(config_factory, failed):
    from unittest.mock import AsyncMock
    config = config_factory()
    config.discord_log_channel_id = 123
    reporter = ScrapeStatusReporter(config)
    reporter.client = SimpleNamespace()
    captured = []
    async def send(**kwargs):
        kwargs['attachments'] = {f.filename: f.fp.read().decode() for f in kwargs.get('files', [])}
        captured.append(kwargs)
        return SimpleNamespace(id=7)
    reporter.log_threads.copy_error = AsyncMock()
    reporter.log_threads.thread_for = AsyncMock(return_value=SimpleNamespace(id=456, send=send))
    titles = ('Backend **Intern** @everyone', 'Data Intern', 'Backend Intern', 'Fourth title ' + 'x' * 500)
    stats = SimpleNamespace(source_results=[ScrapeSourceResult(
        'company_api_example', 'Example', 'failed' if failed else 'fetched',
        new_jobs=4, new_job_titles=titles,
    )], failure_details=[ScrapeFailure('company_api_example', 'ingest', 'Error', 'one row failed')] if failed else [])
    assert await reporter.report(feed_group='company_sources', elapsed_seconds=1, stats=stats) == 7
    assert len(captured) == 3
    embed = captured[1]['embed']
    field = next(f for f in embed.fields if f.name.endswith('Example:'))
    assert '**Newly found (4):**' in field.value
    assert 'Backend \\*\\*Intern\\*\\* @everyone' in field.value
    assert '+ 1 more; see new-jobs.txt.' in field.value
    assert 'not necessarily posted' in embed.description
    assert all(title in captured[0]['attachments']['new-jobs.txt'] for title in titles)
    assert ('scrape-errors.txt' in captured[0]['attachments']) == failed
    assert all(not message['allowed_mentions'].everyone for message in captured)
    assert all(f.fp.closed for f in captured[0]['files'])
    assert all(not message['attachments'] for message in captured[1:])


def test_large_company_new_title_roster_fits_discord_limits(config_factory):
    sources = [ScrapeSourceResult(f'company_{i}', 'Company ' + str(i), 'fetched',
               new_jobs=50, new_job_titles=tuple(('Long [job] **title** ' * 100) + str(j) for j in range(50)))
               for i in range(30)]
    embeds = ScrapeStatusReporter(config_factory())._build_embeds(
        feed_group='company_sources', elapsed_seconds=1,
        stats=SimpleNamespace(source_results=sources), failures=[], failed=False)
    assert all(len(embed) <= 6000 and len(embed.fields) <= 25 for embed in embeds)
    assert all(len(field.value) <= 1024 for embed in embeds for field in embed.fields)
    assert not any(field.name == 'Additional sources' for embed in embeds for field in embed.fields)
    results = [embed for embed in embeds if 'Company results' in embed.title]
    assert len(results) > 1
    assert sum(len(embed.fields) for embed in results) == len(sources)
    assert all('new-jobs.txt' in embed.description for embed in results)
    assert embeds[-1].title.endswith('Run summary')


def test_company_status_displays_phase_timings_and_obeys_embed_limits(config_factory):
    from job_bot.company_sources.runner import CompanySourcePipelineStats

    stats = CompanySourcePipelineStats(collection_seconds=100, publish_seconds=15, source_results=[
        ScrapeSourceResult(source_id=f'company_api_{i}', label=f'Company {i}', status='fetched', timing={
            'fetch_seconds': 30, 'ingest_seconds': 2, 'queue_wait_seconds': 5,
            'request_attempts': 9, 'retry_attempts': 1,
        }) for i in range(25)
    ])
    embeds = ScrapeStatusReporter(config_factory())._build_embeds(feed_group='company_sources',
        elapsed_seconds=115, stats=stats, failures=[], failed=False)
    text = '\n'.join(field.value for embed in embeds for field in embed.fields)
    assert 'Fetch 30.0s · ingest 2.0s · queue 5.0s' in text
    assert '9 HTTP attempts (1 retries)' in text
    assert 'Collection 100.0s · publishing 15.0s' in text
    assert all(len(embed) <= 6000 and len(embed.fields) <= 25 for embed in embeds)
    assert all(len(field.value) <= 1024 for embed in embeds for field in embed.fields)


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['success', 'warning', 'failure', 'empty'])
async def test_company_reports_send_three_distinct_sections_with_only_initial_alert(config_factory, outcome):
    config = config_factory()
    config.discord_log_channel_id = 123
    config.discord_alert_user_id = 456
    channel = FakeLogChannel()
    reporter = ScrapeStatusReporter(config)
    reporter.bind_client(FakeClient(123, channel))
    stats = SimpleNamespace(
        source_results=[ScrapeSourceResult('company_api_ibm', 'IBM', 'failed' if outcome == 'failure' else 'fetched',
                                          observations=3, duplicates=3)],
        observations=3, duplicates=3,
        failure_details=[ScrapeFailure('ibm', 'fetch', 'Error', 'HTTP 500')] if outcome == 'failure' else [],
        warning_details=[ScrapeFailure('ibm', 'retry', 'WARNING', 'Request recovered')] if outcome == 'warning' else [],
    ) if outcome != 'empty' else None
    message_id = await reporter.report(feed_group='company_sources', elapsed_seconds=2, stats=stats)

    assert message_id == 1000
    assert len(channel.messages) == 3
    status, companies, summary = [message[1] for message in channel.messages]
    expected_title = {'success': 'successful', 'warning': 'Warning', 'failure': 'Error', 'empty': 'successful'}[outcome]
    assert status.title.endswith(expected_title)
    assert companies.title.endswith('Company results') and summary.title.endswith('Run summary')
    assert not any(field.name in {'Run summary', 'Run totals'} or field.name.endswith('IBM:') for field in status.fields)
    if outcome == 'empty':
        assert 'No company results' in companies.description
    else:
        assert companies.fields[0].name.endswith('IBM:')
        assert '**IBM:** **0 new** · **3 dupes**' in summary.fields[-1].value
    assert summary.fields[0].name == 'Run totals'
    assert status.timestamp == companies.timestamp == summary.timestamp
    assert all(embed.footer.text == status.footer.text for embed in (companies, summary))
    assert channel.messages[0][0] == ('<@456>' if outcome == 'failure' else None)
    for content, _, mentions in channel.messages[1:]:
        assert content is None and mentions.to_dict() == {'parse': []}


@pytest.mark.asyncio
async def test_company_results_and_summary_paginate_without_losing_sources_or_repeating_ping(config_factory):
    config = config_factory()
    config.discord_log_channel_id = 123
    config.discord_alert_user_id = 456
    channel = FakeLogChannel()
    reporter = ScrapeStatusReporter(config)
    reporter.bind_client(FakeClient(123, channel))
    sources = [ScrapeSourceResult(
        f'company_api_{i}', f'Company {i:03} ' + 'long name ' * 6, 'failed' if i == 0 else 'fetched',
        observations=12, new_jobs=2, duplicates=10,
        timing={'fetch_seconds': 3, 'ingest_seconds': 1, 'queue_wait_seconds': 2,
                'request_attempts': 4, 'retry_attempts': 1},
    ) for i in range(90)]
    failure = ScrapeFailure.from_exception(RuntimeError('HTTP 500 token=private-secret'),
                                           source='company_api_0', stage='fetch')
    stats = SimpleNamespace(source_results=sources, failure_details=[failure], observations=1080,
                            canonical_created=180, duplicates=900, collection_seconds=100, publish_seconds=15)
    await reporter.report(feed_group='company_sources', elapsed_seconds=115, stats=stats)

    embeds = [message[1] for message in channel.messages]
    companies = [embed for embed in embeds if 'Company results' in embed.title]
    summaries = [embed for embed in embeds if 'Run summary' in embed.title]
    assert len(companies) > 1 and len(summaries) > 1
    assert embeds == [embeds[0], *companies, *summaries]
    for pages in (companies, summaries):
        assert all(page.title.endswith(f'({i}/{len(pages)})') for i, page in enumerate(pages, 1))
    roster = [field for embed in companies for field in embed.fields]
    assert len(roster) == len(sources)
    assert roster[0].name.startswith('❌ ')
    counts = '\n'.join(field.value for embed in summaries for field in embed.fields)
    for source in sources:
        assert sum(field.name.endswith(source.label.strip() + ':') for field in roster) == 1
        assert counts.count(f'**{source.label.strip()}:** **2 new** · **10 dupes**') == 1
    assert counts.count('1080 observations · 180 new · 900 dupes') == 1
    assert counts.count('Collection 100.0s · publishing 15.0s') == 1
    assert all('Fetch 3.0s · ingest 1.0s · queue 2.0s' in field.value for field in roster)
    assert all('4 HTTP attempts (1 retries)' in field.value for field in roster)
    assert all(len(embed) <= 3500 and len(embed.fields) <= 10 for embed in embeds[1:])
    assert all(len(embed) <= 6000 and len(embed.title) <= 256 for embed in embeds)
    assert all(len(field.name) <= 256 and len(field.value) <= 1024 for embed in embeds for field in embed.fields)
    assert all('more sources; see application logs' not in str(embed.to_dict()) for embed in embeds)
    assert [message[0] for message in channel.messages].count('<@456>') == 1
    assert all(message[2].to_dict() == {'parse': []} for message in channel.messages[1:])
    details = channel.parent.messages[1].thread.files[0].decode()
    assert all(label in details for label in ('Operation:', 'Observed:', 'Metrics:', 'Expected:', 'Impact:', 'Next:', 'Cause:'))
    assert 'private-secret' not in details + str([embed.to_dict() for embed in embeds])


@pytest.mark.asyncio
@pytest.mark.parametrize('fail_at', [0, 1, 2])
async def test_company_report_send_failure_keeps_initial_receipt_and_closes_attachments(config_factory, caplog, fail_at):
    from unittest.mock import AsyncMock

    config = config_factory()
    config.discord_log_channel_id = 123
    config.discord_alert_user_id = 456
    reporter = ScrapeStatusReporter(config)
    reporter.client = SimpleNamespace()
    attempts = []

    async def send(**kwargs):
        attempts.append(kwargs)
        if len(attempts) - 1 == fail_at:
            raise RuntimeError('Discord send unavailable')
        return SimpleNamespace(id=7)

    reporter.log_threads.copy_error = AsyncMock()
    reporter.log_threads.thread_for = AsyncMock(return_value=SimpleNamespace(id=456, send=send))
    reporter.log_threads.invalidate = AsyncMock()
    result = await reporter.report(feed_group='company_sources', elapsed_seconds=1,
                                   stats=SimpleNamespace(errors=['ibm: HTTP 500']))
    assert result == (None if fail_at == 0 else 7)
    assert len(attempts) == fail_at + 1
    assert attempts[0]['content'] == '<@456>'
    assert all(attempt['content'] is None and attempt['allowed_mentions'].users is False for attempt in attempts[1:])
    assert attempts[0]['file'].fp.closed
    assert f'messages_sent={fail_at} messages_total=3' in caplog.text
    reporter.log_threads.invalidate.assert_awaited_once()
