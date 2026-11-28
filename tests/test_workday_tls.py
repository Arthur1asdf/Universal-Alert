"""Workday TLS compatibility without weakening verification or HTTP recovery."""
import ssl

import pytest

from job_bot.utils.http import HttpResponseError, _workday_ssl_context
from test_company_http_recovery import Response, http_client


SEARCH = 'https://leidos.wd5.myworkdayjobs.com/wday/cxs/leidos/External/jobs'
DETAIL = SEARCH.removesuffix('/jobs') + '/job/Arlington-VA/Software-Engineering-Intern_R-00197526'


@pytest.mark.asyncio
async def test_search_pagination_details_and_retry_share_verified_tls(monkeypatch):
    async def no_wait(_):
        pass

    monkeypatch.setattr('job_bot.utils.http.asyncio.sleep', no_wait)
    http = http_client([Response('{}', status=503), Response('{}'), Response('{}'), Response('{}')])
    for offset in (0, 20):
        await http.post_json(SEARCH, json={'limit': 20, 'offset': offset})
    await http.get_json(DETAIL)
    calls = http._session.request.await_args_list
    contexts = [call.kwargs['ssl'] for call in calls]
    assert len(calls) == 4 and http.retry_attempts == 1
    assert all(context is contexts[0] for context in contexts)
    context = contexts[0]
    assert context.post_handshake_auth
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    assert context.get_ca_certs()
    assert calls[0].kwargs['json'] == calls[1].kwargs['json'] == {'limit': 20, 'offset': 0}
    assert calls[2].kwargs['json']['offset'] == 20
    assert all('headers' not in call.kwargs for call in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('url', [
    'https://example.com/wday/cxs/leidos/External/jobs',
    'https://leidos.myworkdayjobs.com.example.com/wday/cxs/leidos/External/jobs',
    'http://leidos.wd5.myworkdayjobs.com/wday/cxs/leidos/External/jobs',
    'https://leidos.wd5.myworkdayjobs.com/login',
    'https://www.tesla.com/careers/search',
])
async def test_other_hosts_and_non_api_paths_keep_default_tls(url):
    http = http_client([Response('{}')])
    await http.get_json(url)
    assert 'ssl' not in http._session.request.await_args.kwargs


@pytest.mark.asyncio
async def test_workdaysite_and_explicit_context_are_supported():
    url = 'https://tenant.wd1.myworkdaysite.com/wday/cxs/tenant/External/jobs'
    custom = ssl.create_default_context()
    http = http_client([Response('{}'), Response('{}')])
    await http.get_json(url)
    await http.get_json(url, ssl=custom)
    calls = http._session.request.await_args_list
    assert calls[0].kwargs['ssl'].post_handshake_auth
    assert calls[1].kwargs['ssl'] is custom
    assert not custom.post_handshake_auth


@pytest.mark.asyncio
async def test_challenge_still_stops_without_retry_or_transport_switch():
    response = Response('private-body', status=429)
    response.headers.update({'cf-mitigated': 'challenge', 'Content-Type': 'text/html'})
    http = http_client([response], retries=3)
    with pytest.raises(HttpResponseError) as caught:
        await http.post_json(SEARCH, json={'offset': 0})
    assert caught.value.verification_required
    assert caught.value.http_diagnostics['cf_mitigated'] == 'challenge'
    assert response.released and response.read.await_count == 0
    assert http.request_attempts == 1 and http.retry_attempts == 0
    assert http._session.request.await_args.kwargs['ssl'] is _workday_ssl_context()
    assert 'private-body' not in str(caught.value)
