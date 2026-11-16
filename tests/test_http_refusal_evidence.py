"""Protocol evidence distinguishes explicit WAF responses without guessing causes."""
import json

import pytest

from job_bot.company_sources.companies.micron import DETAIL_URL
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpResponseError
from test_company_http_recovery import Response, http_client
from test_pcs_api_company_sources import records
from test_riot_company_source import operator_output


@pytest.mark.asyncio
@pytest.mark.parametrize('source', ['northropgrumman', 'micron'])
@pytest.mark.parametrize('action', ['captcha', None, 'private-token'])
async def test_405_evidence_reaches_operator_without_retry_or_secrets(config_factory, source, action):
    refusal = Response('<html>private-token</html>', status=405)
    refusal.headers = {'Content-Type': 'text/html', 'Set-Cookie': 'private-token',
                       'Allow': 'GET, POST', 'Retry-After': '7200', 'X-Private': 'private-token'}
    if action is not None:
        refusal.headers['X-Amzn-Waf-Action'] = action
    replies = [refusal]
    if source == 'northropgrumman':
        replies.insert(0, Response(json.dumps({'status': 200, 'error': {}, 'data': {
            'sortBy': 'timestamp', 'positions': records(source)[:1],
        }})))
    http = http_client(replies)
    adapter = create_company_source(source, http)
    with pytest.raises(HttpResponseError) as caught:
        if source == 'micron':
            await adapter._get(DETAIL_URL, {'domain': 'micron.com', 'position_id': '42229210'},
                               'detail/validation job_id=42229210')
        else:
            await adapter.fetch()
    assert http.request_count == (2 if source == 'northropgrumman' else 1)
    assert http.retry_attempts == 0 and refusal.released
    output = await operator_output(config_factory(), caught.value)
    for evidence in ('HTTP 405', 'GET,POST', '7200', 'waf_action', 'request_elapsed_seconds',
                     'source_elapsed_seconds', 'body_chars', 'no immediate adapter retry' if source == 'micron'
                     else 'No adapter retry'):
        assert evidence in output['attachment']
    assert 'private-token' not in str(output) and output['mention']
    if action == 'captcha':
        assert 'response header identifies AWS WAF CAPTCHA' in output['attachment']
    else:
        assert 'AWS WAF CAPTCHA' not in output['attachment']


@pytest.mark.asyncio
async def test_unknown_protocol_header_values_are_not_copied():
    response = Response('private-body', status=405)
    response.headers.update({'Allow': 'GET, private-token', 'Retry-After': 'private-token',
                             'x-amzn-waf-action': 'private-token'})
    http = http_client([response])
    with pytest.raises(HttpResponseError) as caught:
        await http.request('GET', 'https://example.com/search?token=private-token')
    assert caught.value.http_diagnostics['allow_methods'] == 'unrecognized'
    assert caught.value.http_diagnostics['retry_after_seconds'] == 'present/non-numeric'
    assert caught.value.http_diagnostics['waf_action'] == 'unrecognized'
    assert 'private-token' not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('transport', ['aiohttp', 'curl'])
@pytest.mark.parametrize('status,action,identified', [
    (405, 'captcha', True), (202, 'challenge', True),
    (405, 'challenge', False), (403, 'captcha', False),
])
async def test_verification_requires_matching_status_and_header(transport, status, action, identified):
    from test_http import FakeCurlResponse, _impersonating

    if transport == 'curl':
        response = FakeCurlResponse(status, text='<html>private-token</html>')
        http, _ = _impersonating([response], retries=2)
    else:
        response = Response('<html>private-token</html>', status=status)
        http = http_client([response])
    response.headers.update({'X-Amzn-Waf-Action': action, 'Set-Cookie': 'private-token'})
    with pytest.raises(HttpResponseError) as caught:
        await http.get_json('https://example.com/search')
    assert ('response header identifies AWS WAF' in str(caught.value)) is identified
    assert caught.value.http_diagnostics['waf_action'] == action
    assert http.request_attempts == 1 and http.retry_attempts == 0
    assert 'private-token' not in str(caught.value)
