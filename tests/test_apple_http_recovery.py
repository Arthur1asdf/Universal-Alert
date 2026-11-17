"""Apple transport recovery, durable refusals and rendered operator evidence."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.apple import AppleSource
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.utils.http import HttpResponseError, HttpTimeoutError
from test_apple_company_source import client
from test_company_http_recovery import Response, backoff, http_client
from test_riot_company_source import operator_output


def transport(failure):
    """Replay public fixtures through the real shared client's HTTP boundary."""
    fixture = client()
    normal = fixture.request.side_effect

    async def send(method, url, **kwargs):
        failed = failure(method, url, kwargs)
        if failed is not None:
            return failed
        raw = await normal(method, url, **kwargs)
        response = Response(await raw.text(), status=raw.status)
        response.headers.update(raw.headers)
        return response

    return http_client(send, retries=1)


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [200, 429, 503])
async def test_search_challenge_retains_durable_deadline_after_valid_page(
        status, config_factory, backoff):
    replies = []

    def fail(method, url, kwargs):
        if method == 'POST' and kwargs['json']['page'] == 2:
            response = Response('private-token', status=status)
            response.headers.update({'cf-mitigated': 'challenge', 'Content-Type': 'text/html'})
            replies.append(response)
            return response

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    http = transport(fail)
    try:
        runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        with pytest.raises(HttpResponseError) as caught:
            await runner.run('apple', http)
        assert caught.value.verification_required and caught.value.status == status
        output = await operator_output(config, caught.value)
        for value in ('company_api_apple', "query='US internships' page=2", 'cf_mitigated',
                      'verification_attempts', 'no earlier than', 'Expected:', 'Impact:', 'Next:',
                      'request_elapsed_seconds', 'attempts=1', 'no partial observations'):
            assert value in output['attachment']
        assert 'private-token' not in str(output)
        assert http.request_attempts == 4 and http.retry_attempts == 0
        assert len(replies) == 1 and replies[0].released
        replies[0].read.assert_not_awaited()
        pipeline.ingest_observations.assert_not_awaited()
        saved = await database.get_latest_source_run(AppleSource.source_id)
        metadata = json.loads(saved['metadata'])
        assert metadata['verification_attempts'] == 1 and metadata['refusal_backoff_seconds'] == 7200
        assert 'rate_limit_attempts' not in metadata and 'private-token' not in saved['error']
        restarted = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        skipped = await restarted.run('apple', http)
        assert skipped.skipped and skipped.skip_reason == 'verification cooldown'
        assert http.request_attempts == 4 and await database.get_latest_source_run(AppleSource.source_id) == saved
        assert await database.get_delivery_counts() == {}
        backoff.assert_not_awaited()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_csrf_header_timeout_keeps_measured_attempts_and_context(config_factory, backoff):
    def fail(method, url, kwargs):
        if url == AppleSource.csrf_url:
            raise TimeoutError('private-token')

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    http = transport(fail)
    try:
        with pytest.raises(HttpTimeoutError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('apple', http)
        output = await operator_output(config, caught.value)
        for value in ('CSRF initialization', 'page=1', 'attempts=2', 'request_elapsed_seconds',
                      'attempt_elapsed_seconds', 'waiting for response headers',
                      'Expected:', 'Impact:', 'Next:', 'no partial observations'):
            assert value in output['attachment']
        assert 'private-token' not in str(output)
        assert http.request_attempts == 2 and http.retry_attempts == 1
        pipeline.ingest_observations.assert_not_awaited()
        backoff.assert_awaited_once_with(1)
    finally:
        await database.close()
