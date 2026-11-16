from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
import pytest_asyncio

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.runner import CompanySourcePipeline
from job_bot.database import Database
from job_bot.error_alerts import DiscordErrorAlerts, capture_error_logs, include_logged_errors
from job_bot.scrape_status import ScrapeStatusReporter
from job_bot.utils.http import AsyncHttpClient
from test_proxy_routing import Response


@pytest_asyncio.fixture
async def retry_bot(config_factory, monkeypatch):
    config = config_factory()
    config.request_retries = 2
    config.discord_log_channel_id = 333
    config.discord_alert_user_id = 123
    now = [datetime(2026, 9, 17, tzinfo=UTC).timestamp()]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(now[0], tz=tz)

    monkeypatch.setattr("job_bot.company_sources.runner.datetime", Clock)
    monkeypatch.setattr("job_bot.scrape_status.datetime", Clock)
    monkeypatch.setattr("job_bot.utils.proxy_routing.time.monotonic", lambda: now[0])
    monkeypatch.setattr("job_bot.database._utc_now", lambda: Clock.now(UTC).isoformat())
    monkeypatch.setenv("MICROSOFT_PROXY_URLS", "http://proxy.example:10001,http://proxy.example:10002")

    class Source:
        source_id = "company_api_microsoft"
        company_name = "Microsoft"
        source_url = "https://microsoft.example/jobs"
        pages = 1

        def __init__(self, http):
            self.http = http

        async def fetch(self):
            for page in range(self.pages):
                response = await self.http.request("GET", self.source_url, params={"page": page})
                response.release()
            return CompanySourceResult(source_id=self.source_id, observations=[], pages_checked=self.pages, content_sha="snapshot")

    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, "microsoft", Source)
    responses, calls = [], []

    class Client(AsyncHttpClient):
        async def __aenter__(self):
            async def request(method, url, **kwargs):
                calls.append(kwargs)
                return responses.pop(0)
            self._session = SimpleNamespace(request=request, close=AsyncMock())
            return self

    database = Database(config.sqlite_db_path)
    await database.initialize()
    publisher = SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0)))

    def pipeline(source_key="microsoft"):
        return CompanySourcePipeline(
            config=config, database=database, feed_pipeline=SimpleNamespace(publisher=publisher),
            source_keys=(source_key,), http_client_factory=Client,
        )

    attachments = []
    async def send(**kwargs):
        attachments.append(kwargs['file'].fp.getvalue().decode() if 'file' in kwargs else '')
        return SimpleNamespace(id=1)
    channel = SimpleNamespace(id=333, send=AsyncMock(side_effect=send))
    threads = SimpleNamespace(copy_error=AsyncMock(), config=config, thread_for=AsyncMock(return_value=channel), invalidate=AsyncMock())
    reporter = ScrapeStatusReporter(config, log_threads=threads)
    reporter.client = object()
    handler = DiscordErrorAlerts(threads)
    logging.getLogger().addHandler(handler)

    async def run_and_report(instance):
        with capture_error_logs("company_sources") as errors:
            stats = await instance.run()
        stats = include_logged_errors(stats, errors)
        first = channel.send.call_count
        await reporter.report(feed_group="company_sources", elapsed_seconds=0, stats=stats)
        messages = [call.kwargs for call in channel.send.call_args_list[first:]]
        assert len(messages) == 3
        assert all(message['content'] is None and message['allowed_mentions'].users is False for message in messages[1:])
        return stats, {**messages[0], 'attachment': attachments[first],
                       'companies': messages[1]['embed'], 'summary': messages[2]['embed']}

    try:
        yield SimpleNamespace(
            config=config, database=database, now=now, responses=responses, calls=calls,
            pipeline=pipeline, run=run_and_report, source=Source,
        )
    finally:
        logging.getLogger().removeHandler(handler)
        await database.close()


@pytest.mark.asyncio
async def test_rate_limit_retries_warn_then_ping_only_after_budget_is_exhausted(retry_bot):
    bot = retry_bot
    pipeline = bot.pipeline()
    for attempt in range(1, 4):
        bot.responses.append(Response(429, {"Retry-After": "3600"}))
        stats, sent = await bot.run(pipeline)
        row = await bot.database.get_latest_source_run(bot.source.source_id)
        assert json.loads(row["metadata"])["rate_limit_attempts"] == attempt
        if attempt <= 2:
            assert row["status"] == stats.source_results[0].status == "retry_pending"
            assert stats.errors == stats.failure_details == []
            assert sent["content"] is None and sent["allowed_mentions"].users is False
            assert sent["embed"].color == discord.Color.orange()
            assert "waiting for a retry" in sent["embed"].description
            assert any("retry pending" in field.value for field in sent["companies"].fields)
            assert "file" not in sent
            # Skipping a cooldown neither consumes an attempt nor extends it.
            deadline = json.loads(row["metadata"])["retry_at"]
            bot.now[0] += 100
            skipped, _ = await bot.run(pipeline)
            assert skipped.sources_skipped == 1
            assert len(bot.calls) == attempt
            unchanged = await bot.database.get_latest_source_run(bot.source.source_id)
            assert unchanged == row
            assert json.loads(unchanged["metadata"])["retry_at"] == deadline
            bot.now[0] += 3501
        else:
            assert row["status"] == "error" and stats.source_results[0].status == "failed"
            assert len(stats.errors) == len(stats.failure_details) == 1
            assert sent["content"] == "<@123>"
            assert [user.id for user in sent["allowed_mentions"].users] == [123]
            assert sent["embed"].color == discord.Color.red()
            assert "allowance exhausted" in stats.failure_details[0].message
            assert "1 error" in sent["summary"].fields[0].value
            assert "file" in sent
    assert [call["proxy"] for call in bot.calls] == ["http://proxy.example:10001"] * 3


@pytest.mark.asyncio
async def test_restart_preserves_cooldown_and_success_resets_retry_budget(retry_bot):
    bot = retry_bot
    bot.responses.append(Response(429, {"Retry-After": "7200"}))
    await bot.run(bot.pipeline())
    bot.now[0] += 100
    restarted = bot.pipeline()
    pending, sent = await bot.run(restarted)
    assert pending.source_results[0].status == "retry_pending"
    assert len(bot.calls) == 1 and sent["content"] is None
    assert "next run in: **2h" in next(field.value for field in sent["companies"].fields if field.name == "⏳ Microsoft:")
    bot.now[0] += 7101
    bot.responses.append(Response())
    recovered, sent = await bot.run(restarted)
    assert recovered.source_results[0].status == "fetched"
    assert sent["content"] is None
    assert sent["embed"].color == discord.Color.orange()
    assert "fetched successfully after 1" in recovered.warning_details[0].message
    assert (await bot.database.get_latest_source_run(bot.source.source_id))["status"] == "success"
    bot.responses.append(Response(429))
    again, _ = await bot.run(restarted)
    assert again.source_results[0].status == "retry_pending"
    row = await bot.database.get_latest_source_run(bot.source.source_id)
    assert json.loads(row["metadata"])["rate_limit_attempts"] == 1


@pytest.mark.asyncio
async def test_upgrade_honors_already_recorded_429_cooldown(retry_bot):
    bot = retry_bot
    await bot.database.record_source_run(
        source_name=bot.source.source_id, track="company_api", status="error",
        jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
        metadata={"source_key": "microsoft"},
        error=f"Request to {bot.source.source_url} returned 429; retry after 3600 seconds",
    )
    bot.now[0] += 900
    stats, sent = await bot.run(bot.pipeline())
    assert stats.source_results[0].status == "retry_pending"
    assert bot.calls == []
    assert sent["content"] is None
    assert stats.source_results[0].next_due_at == datetime.fromtimestamp(bot.now[0] + 2700, UTC)


@pytest.mark.asyncio
async def test_leidos_adapter_wording_preserves_saved_cooldown_and_escalation(retry_bot):
    from job_bot.company_sources.companies.leidos import LeidosSource
    from job_bot.utils.http import extract_http_status
    from test_company_http_recovery import Response as HttpResponse

    bot = retry_bot
    for attempt, delay in enumerate((3600, 3600, 3600, 7200), 1):
        refusal = HttpResponse('private-token', status=429)
        refusal.headers['Retry-After'] = '3600'
        bot.responses.append(refusal)
        stats, sent = await bot.run(bot.pipeline('leidos'))
        row = await bot.database.get_latest_source_run(LeidosSource.source_id)
        metadata = json.loads(row['metadata'])
        # This is the real adapter's wording, which the old text parser misses.
        assert extract_http_status(row['error']) is None
        assert metadata['rate_limit_attempts'] == attempt
        assert metadata['refusal_backoff_seconds'] == delay
        assert stats.source_results[0].next_due_at.timestamp() == bot.now[0] + delay
        assert len(bot.calls) == attempt and refusal.released
        if attempt <= 2:
            assert sent['content'] is None
            assert f'retry {attempt} of 2' in stats.warning_details[0].message
        else:
            assert sent['content'] == '<@123>'
            for text in ('company_api_leidos', 'HTTP 429', f'{attempt} consecutive rate-limited polls',
                         'refusal_backoff_seconds', str(delay), 'no earlier than',
                         'network_attempts=1', 'transport_retries=0', 'no partial observations'):
                assert text in sent['attachment']
        assert 'private-token' not in row['error'] + str(sent.get('attachment', ''))
        bot.now[0] += delay - 1
        skipped, _ = await bot.run(bot.pipeline('leidos'))
        assert skipped.sources_skipped == 1 and len(bot.calls) == attempt
        assert await bot.database.get_latest_source_run(LeidosSource.source_id) == row
        assert await bot.database.get_delivery_counts() == {}
        bot.now[0] += 2

    bot.responses.extend(HttpResponse('{"jobPostings":[],"total":0,"facets":[]}') for _ in LeidosSource.queries)
    recovered, _ = await bot.run(bot.pipeline('leidos'))
    assert recovered.source_results[0].status == 'fetched'
    assert (await bot.database.get_latest_source_run(LeidosSource.source_id))['status'] == 'success'
    refusal = HttpResponse(status=429)
    refusal.headers['Retry-After'] = '3600'
    bot.responses.append(refusal)
    await bot.run(bot.pipeline('leidos'))
    row = await bot.database.get_latest_source_run(LeidosSource.source_id)
    assert json.loads(row['metadata'])['rate_limit_attempts'] == 1


@pytest.mark.parametrize('status', ['success', 'unavailable', 'html_warning'])
def test_other_run_statuses_do_not_restore_stale_rate_limit_fields(status):
    from job_bot.company_sources.runner import CompanySourceRunner

    previous = dict(status=status, error='returned 429', metadata=json.dumps({
        'rate_limit_attempts': 4, 'retry_at': '2026-11-16T21:00:00+00:00'}))
    assert CompanySourceRunner._rate_limit_state(previous) == (0, None)


@pytest.mark.asyncio
async def test_no_retry_budget_pings_immediately(retry_bot):
    bot = retry_bot
    bot.config.request_retries = 0
    bot.responses.append(Response(429))
    stats, sent = await bot.run(bot.pipeline())
    assert stats.source_results[0].status == "failed"
    assert sent["content"] == "<@123>"


@pytest.mark.asyncio
async def test_repeated_rate_limits_back_off_after_alert_budget(retry_bot):
    bot = retry_bot
    for attempt, delay in enumerate((3600, 3600, 3600, 7200, 14400, 172800), 1):
        bot.responses.append(Response(429, {"Retry-After": str(172800 if attempt == 6 else 3600)}))
        stats, sent = await bot.run(bot.pipeline())
        row = await bot.database.get_latest_source_run(bot.source.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == attempt
        assert metadata['refusal_backoff_seconds'] == delay
        assert stats.source_results[0].next_due_at.timestamp() == bot.now[0] + delay
        if attempt > 2:
            attachment = sent['attachment']
            assert f'{attempt} consecutive rate-limited polls' in attachment
            assert 'Later polls remain scheduled' in attachment
            assert 'refusal_backoff_seconds' in attachment and str(delay) in attachment
            assert 'no earlier than' in attachment and sent['content'] == '<@123>'
        bot.now[0] += delay - 1
        skipped, _ = await bot.run(bot.pipeline())
        assert skipped.sources_skipped == 1 and len(bot.calls) == attempt
        assert await bot.database.get_latest_source_run(bot.source.source_id) == row
        bot.now[0] += 2


@pytest.mark.asyncio
@pytest.mark.parametrize('header,status,action', [('X-Amzn-Waf-Action', 405, 'captcha'),
    ('X-Amzn-Waf-Action', 202, 'challenge'), ('cf-mitigated', 429, 'challenge'),
    ('cf-mitigated', 403, 'challenge'), ('cf-mitigated', 200, 'challenge')])
async def test_explicit_verification_persists_backoff_and_recovers(retry_bot, header, status, action):
    bot = retry_bot
    for attempt, delay in enumerate((3600, 7200, 14400, 28800, 57600, 86400, 86400), 1):
        bot.responses.append(Response(status, {header: action, 'Set-Cookie': 'private-token'}))
        stats, sent = await bot.run(bot.pipeline())
        row = await bot.database.get_latest_source_run(bot.source.source_id)
        metadata = json.loads(row['metadata'])
        assert row['status'] == 'error' and sent['content'] == '<@123>'
        assert metadata['verification_attempts'] == attempt
        assert metadata['refusal_backoff_seconds'] == delay
        assert stats.source_results[0].next_due_at.timestamp() == bot.now[0] + delay
        attachment = sent['attachment']
        for text in ('Verification is required', 'verification_attempts', 'refusal_backoff_seconds',
                     'no partial observations', 'no earlier than', 'does not solve challenges'):
            assert text in attachment
        assert 'private-token' not in attachment
        assert (await bot.database.get_stats())['total_canonical_jobs'] == 0
        assert await bot.database.get_delivery_counts() == {}
        bot.now[0] += delay - 1
        skipped, quiet = await bot.run(bot.pipeline())
        assert skipped.sources_skipped == 1 and len(bot.calls) == attempt
        assert skipped.source_results[0].skip_reason == 'verification cooldown'
        assert quiet['content'] is None
        assert await bot.database.get_latest_source_run(bot.source.source_id) == row
        bot.now[0] += 2
    bot.responses.append(Response())
    recovered, _ = await bot.run(bot.pipeline())
    assert recovered.source_results[0].status == 'fetched'
    bot.responses.append(Response(status, {header: action, 'Retry-After': '172800'}))
    await bot.run(bot.pipeline())
    metadata = json.loads((await bot.database.get_latest_source_run(bot.source.source_id))['metadata'])
    assert metadata['verification_attempts'] == 1 and metadata['refusal_backoff_seconds'] == 172800


@pytest.mark.asyncio
@pytest.mark.parametrize('status,headers', [(405, {}), (405, {'x-amzn-waf-action': 'challenge'}),
                                         (403, {'x-amzn-waf-action': 'captcha'})])
async def test_ambiguous_refusal_does_not_create_verification_state(retry_bot, status, headers):
    bot = retry_bot
    bot.responses.append(Response(status, headers))
    stats, sent = await bot.run(bot.pipeline())
    metadata = json.loads((await bot.database.get_latest_source_run(bot.source.source_id))['metadata'])
    assert 'verification_attempts' not in metadata
    assert stats.source_results[0].next_due_at is None and sent['content'] == '<@123>'


@pytest.mark.asyncio
async def test_successful_page_does_not_reset_an_incomplete_sources_retry_budget(retry_bot):
    bot = retry_bot
    bot.source.pages = 2
    pipeline = bot.pipeline()
    bot.responses.append(Response(429))
    await bot.run(pipeline)
    bot.now[0] += 3601
    bot.responses.extend([Response(), Response(429)])
    stats, sent = await bot.run(pipeline)
    assert stats.source_results[0].status == "retry_pending"
    assert "retry 2 of 2" in stats.warning_details[0].message
    assert sent["content"] is None
    row = await bot.database.get_latest_source_run(bot.source.source_id)
    assert json.loads(row["metadata"])["rate_limit_attempts"] == 2


@pytest.mark.asyncio
async def test_retry_state_write_failure_remains_an_error(retry_bot, monkeypatch):
    bot = retry_bot
    monkeypatch.setattr(bot.database, "record_source_run", AsyncMock(side_effect=RuntimeError("database write failed")))
    bot.responses.append(Response(429))
    stats, sent = await bot.run(bot.pipeline())
    assert stats.source_results[0].status == "failed"
    assert any("database write failed" in failure.message for failure in stats.failure_details)
    assert sent["content"] == "<@123>"
