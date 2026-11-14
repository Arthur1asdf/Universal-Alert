"""Wells Fargo HTML search recovery through the HTTP client and operator report."""
import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.wellsfargo import WellsFargoSource
from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.utils.http import HttpResponseError, HttpTimeoutError
from test_added_workday_sources import client, job
from test_company_http_recovery import Response, backoff, http_client
from test_riot_company_source import operator_output


@pytest.mark.asyncio
@pytest.mark.parametrize('final', ['success', 'html', 'json', 'envelope', '429', '503', 'timeout'])
async def test_search_recovery_preserves_progress_and_failure_evidence(
        final, config_factory, monkeypatch, backoff, caplog):
    pause = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.wellsfargo.asyncio', SimpleNamespace(sleep=pause))
    caplog.set_level(logging.INFO)
    a, b = job('wellsfargo'), job('wellsfargo', 2)
    normal = client('wellsfargo', [a, b], [[a['row']], [b['row']]]).request.side_effect
    replies, offsets = [], []
    html = '<html>private-token</html>'

    async def send(method, url, **kwargs):
        offset = kwargs['json']['offset'] if method == 'POST' else None
        if offset is not None:
            offsets.append(offset)
        if offset == 1 and (offsets.count(1) == 1 or final == 'html'):
            reply = Response(html)
            reply.headers['Content-Type'] = 'text/html'
        elif offset == 1 and final != 'success':
            reply = Response('{"secret":"private-token"}' if final == 'envelope' else '{private-token',
                             status=int(final) if final in {'429', '503'} else 200,
                             error=TimeoutError('private-token') if final == 'timeout' else None)
        else:
            reply = Response(await (await normal(method, url, **kwargs)).text())
        replies.append(reply)
        return reply

    http = http_client(send, retries=1)
    config = config_factory()
    config.request_retries = 1
    database = Database(config.sqlite_db_path)
    await database.initialize()
    if final == 'html':
        # Exercise persistent-failure diagnostics after the two quiet polls.
        await database.record_source_run(source_name=WellsFargoSource.source_id, track='company_api',
            status='html_warning', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata={'consecutive_html_failures': 2, 'html_failure_scope': WellsFargoSource.source_url})
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        if final == 'success':
            result = await WellsFargoSource(http).fetch()
            assert len(result.observations) == 2 and result.pages_checked == 6
            expected = await WellsFargoSource(client('wellsfargo', [a, b])).fetch()
            assert result.content_sha == expected.content_sha
            assert offsets == [0, 1, 1, 2]
            assert not any(r.levelno >= logging.WARNING for r in caplog.records)
        else:
            runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
            if final == '429':
                result = await runner.run('wellsfargo', http)
                assert result.retry_pending
                saved = await database.get_latest_source_run(WellsFargoSource.source_id)
                assert 'HTML recovery' in saved['error'] and 'private-token' not in saved['error']
            else:
                error_type = HttpTimeoutError if final == 'timeout' else HttpResponseError if final == '503' else PublicInventoryError
                with pytest.raises(error_type) as caught:
                    await runner.run('wellsfargo', http)
                evidence = caught.value.alert_metrics
                assert evidence['initial_html_status'] == 200
                assert evidence['initial_html_body_chars'] == len(html)
                assert evidence['initial_html_logical_requests'] == 2
                assert evidence['logical_requests'] == 3
                assert evidence['raw_rows'] == evidence['unique_ids'] == 1
                assert evidence['html_recovery_requests'] == evidence['max_html_recovery_requests'] == 1
                assert evidence['request_attempts'] == (2 if final in {'503', 'timeout'} else 1)
                sent = await operator_output(config, caught.value)
                for fragment in ('company_api_wellsfargo', 'offset=1', 'limit=20', 'initial_html_body_chars',
                                 'html_recovery_requests', 'request_elapsed_seconds', 'timeout_total_seconds',
                                 'Expected:', 'Impact:', 'Next:', 'Cause:', 'No further', 'no partial'):
                    assert fragment in sent['attachment']
                assert 'No adapter retry' not in sent['attachment']
                assert 'private-token' not in sent['attachment'] + sent['embed']
            assert offsets == [0, 1, 1] + ([1] if final in {'503', 'timeout'} else [])
            pipeline.ingest_observations.assert_not_awaited()
            assert await database.get_delivery_counts() == {}
        pause.assert_awaited_once_with(1)
        assert all(reply.released for reply in replies)
        assert 'private-token' not in caplog.text
        # The repeated request retains the exact endpoint, body and headers.
        calls = http._session.request.await_args_list
        assert calls[1] == calls[2]
        if final == '429':
            backoff.assert_not_awaited()
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['json', 'envelope', '403', 'detail_html'])
async def test_recovery_applies_only_to_http_200_search_html(case, monkeypatch):
    pause = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.wellsfargo.asyncio', SimpleNamespace(sleep=pause))
    reply = Response('<html>private-token</html>' if case in {'403', 'detail_html'} else
                     '{}' if case == 'envelope' else '{private-token', status=403 if case == '403' else 200)
    http = http_client([reply])
    source = WellsFargoSource(http)
    with pytest.raises(HttpResponseError if case == '403' else PublicInventoryError):
        if case == 'detail_html':
            await source.request_json('GET', source.api_url + '/job/test', 'detail job_id=test')
        else:
            await source.search(160)
    assert http.request_count == 1 and reply.released
    pause.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancellation_during_recovery_wait_stays_cancellation(monkeypatch):
    pause = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr('job_bot.company_sources.companies.wellsfargo.asyncio', SimpleNamespace(sleep=pause))
    reply = Response('<html>private-token</html>')
    http = http_client([reply])
    with pytest.raises(asyncio.CancelledError):
        await WellsFargoSource(http).search(160)
    assert http.request_count == 1 and reply.released


@pytest.mark.asyncio
async def test_html_during_rewind_verification_repeats_the_boundary(monkeypatch):
    pause = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.wellsfargo.asyncio', SimpleNamespace(sleep=pause))
    a, b = job('wellsfargo'), job('wellsfargo', 2)
    normal = client('wellsfargo', [a, b], [[a['row']], [b['row']]], rewind=True).request.side_effect
    offsets = []

    async def request(method, url, **kwargs):
        if method == 'POST':
            offset = kwargs['json']['offset']
            offsets.append(offset)
            if offset == 2 and offsets.count(2) == 2:
                return Response('<html>private-token</html>')
        return await normal(method, url, **kwargs)

    result = await WellsFargoSource(SimpleNamespace(request=AsyncMock(side_effect=request))).fetch()
    assert len(result.observations) == 2
    assert offsets == [0, 1, 2, 2, 2, 0]
    pause.assert_awaited_once_with(1)
