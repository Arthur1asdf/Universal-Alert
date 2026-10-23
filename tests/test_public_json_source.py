"""Shared public-board failures retain evidence at the operator boundary."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.public_json import PublicInventoryError, PublicJsonSource
from test_company_http_recovery import Response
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
