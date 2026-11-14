"""Shared public-board failures retain evidence at the operator boundary."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.public_json import PublicInventoryError, PublicJsonSource, UnexpectedHtmlError
from test_company_http_recovery import Response, backoff
from test_riot_company_source import operator_output


class Source(PublicJsonSource):
    source_id = 'company_api_test'
    company_name = 'Test Careers'


@pytest.mark.asyncio
@pytest.mark.parametrize('body', ['<html>private-token</html>', '{private-token'])
async def test_invalid_json_reaches_operator_without_body_or_cookie(config_factory, body):
    source = Source(SimpleNamespace(request=AsyncMock(return_value=Response(body))))
    with pytest.raises(PublicInventoryError) as caught:
        await source.request_json('GET', 'https://careers.example/jobs', 'search page=2')
    output = await operator_output(config_factory(), caught.value)
    report = output['attachment']
    for evidence in ('company_api_test', 'search page=2', 'valid JSON',
                     'body_chars', 'request_elapsed_seconds', 'source_elapsed_seconds',
                     'unavailable', 'no partial', 'next scheduled poll', 'No adapter retry'):
        assert evidence in report
    assert 'private-token' not in report + output['embed']


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['conflict', 'row_cap'])
async def test_collection_limits_and_conflicts_reach_operator(config_factory, failure):
    source = Source(None)
    source.context = 'search page=2'
    seen = {}
    source.add_page([{'id': '1', 'title': 'First'}], seen, lambda row: row)
    source.max_rows = 1 if failure == 'row_cap' else 100
    with pytest.raises(PublicInventoryError) as caught:
        source.add_page([{'id': '1', 'title': 'Changed'}], seen, lambda row: row)
    output = await operator_output(config_factory(), caught.value)
    report = output['attachment']
    assert ('at most 1 raw rows' if failure == 'row_cap' else 'conflicting job_id=1') in report
    assert 'no partial observations or deliveries' in report
    assert 'next scheduled poll' in report
    assert caught.value.alert_metrics['raw_rows'] == 2
    assert caught.value.alert_metrics['unique_ids'] == 1


@pytest.mark.asyncio
async def test_text_transport_returns_complete_html_and_recovers_in_shared_budget(backoff):
    from test_company_http_recovery import http_client
    failed = Response(error=TimeoutError('private-token'))
    complete = Response('<html>public hydration</html>')
    http = http_client([failed, complete])
    source = Source(http)
    assert await source.request_text('GET', 'https://careers.example/job', 'detail job=123') == complete.body
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (1, 2, 1)
    assert failed.released and complete.released


@pytest.mark.asyncio
async def test_text_transport_exhaustion_keeps_safe_operator_evidence(config_factory, backoff):
    from job_bot.utils.http import HttpTimeoutError
    from test_company_http_recovery import http_client
    replies = [Response(error=TimeoutError('private-token')) for _ in range(3)]
    source = Source(http_client(replies))
    with pytest.raises(HttpTimeoutError) as caught:
        await source.request_text('GET', 'https://careers.example/job', 'detail job=123')
    output = await operator_output(config_factory(), caught.value)
    for evidence in ('detail job=123', 'HTTP 200', 'attempts=3', 'limit=3', 'no partial', 'Next:', 'timeout_total_seconds'):
        assert evidence in output['attachment']
    assert 'private-token' not in str(output)
    assert all(response.released for response in replies)


@pytest.mark.asyncio
@pytest.mark.parametrize('body,is_html', [
    ('<!DOCTYPE html><html>private-token</html>', True),
    ('\ufeff\n<HTML><body>private-token</body></HTML>', True),
    ('<body>private-token</body>', True),
    ('<htmlish>private-token</htmlish>', False),
    ('{"broken": "<html>private-token</html>', False),
    ('<!DOCTYPE urlset [<!ENTITY x "private-token">]><urlset/>', False),
    ('<urlset>', False), ('{private-token', False),
])
async def test_html_document_signal_does_not_guess_from_parse_failure(body, is_html):
    source = Source(SimpleNamespace(request=AsyncMock(return_value=Response(body))))
    with pytest.raises(PublicInventoryError) as caught:
        await source.request_json('GET', 'https://careers.example/jobs', 'search page=2')
    assert isinstance(caught.value, UnexpectedHtmlError) is is_html
    assert caught.value.alert_metrics['status'] == 200
    assert caught.value.alert_metrics['body_chars'] == len(body)
    assert 'private-token' not in str(caught.value)


@pytest.mark.asyncio
async def test_html_mime_does_not_turn_valid_json_into_a_failure():
    reply = Response('{"jobPostings": []}')
    reply.headers['Content-Type'] = 'text/html'
    source = Source(SimpleNamespace(request=AsyncMock(return_value=reply)))
    assert await source.request_json('GET', 'https://careers.example/jobs', 'search') == {'jobPostings': []}
