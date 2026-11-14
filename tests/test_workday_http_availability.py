"""Recognize explicit public Workday outages without suppressing other HTTP failures."""
import asyncio

import pytest

from job_bot.utils.http import HttpResponseError, HttpTimeoutError, WorkdayUnavailableError
from test_company_http_recovery import Response, http_client

URL = 'https://redhat.wd5.myworkdayjobs.com/wday/cxs/redhat/Jobs/jobs'
# Minimal synthetic page with the visible markers observed on November 13, 2026.
BODY = '''<html><script>captcha; private-token</script><style>.captcha {}</style>
<p>An error occurred. Please contact Workday Support if the problem persists.</p>
<h1>Web server is down</h1><p>The web server is not returning a connection.</p>
<p>Error reference number: 521</p><p>Client IP: private-token; Support ID: private-token</p></html>'''


def outage_response(*, body=BODY, status=521, server='cloudflare', mime='text/html', url=URL, error=None):
    response = Response(body, status=status, error=error)
    response.headers.update({'Server': server, 'Content-Type': mime})
    response.url = url
    return response


@pytest.mark.asyncio
@pytest.mark.parametrize('expected_status', [(200,), tuple(range(100, 600))])
async def test_verified_outage_is_typed_even_when_adapter_accepts_all_statuses(expected_status):
    response = outage_response()
    http = http_client([response])
    with pytest.raises(WorkdayUnavailableError) as caught:
        await http.request('POST', URL, expected_status=expected_status)
    evidence = caught.value.http_diagnostics
    assert evidence['status'] == 521 and evidence['body_chars'] == len(BODY)
    assert evidence['attempts'] == 1 and evidence['timeout_total_seconds'] == 20
    assert response.released and http.request_attempts == 1 and http.retry_attempts == 0
    assert 'private-token' not in str(caught.value)
    assert 'No immediate retry' in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'body': '<html>Unknown failure</html>'}, {'body': '<script>' + BODY[BODY.index('<p>'):] + '</script>'},
    {'body': BODY + '<p>Verify you are human</p>'}, {'body': BODY.replace('521', '522')},
    {'server': 'other'}, {'mime': 'application/json'}, {'status': 403}, {'status': 503},
    {'url': 'https://example.com/wday/cxs/redhat/Jobs/jobs'},
    {'url': 'https://redhat.myworkdayjobs.com.example.com/wday/cxs/redhat/Jobs/jobs'},
    {'url': 'http://redhat.wd5.myworkdayjobs.com/wday/cxs/redhat/Jobs/jobs'},
    {'url': 'https://redhat.wd5.myworkdayjobs.com/login'},
])
async def test_ambiguous_or_unrelated_failures_remain_errors(changes):
    response = outage_response(**changes)
    http = http_client([response], retries=0)
    with pytest.raises(HttpResponseError) as caught:
        await http.request('POST', changes.get('url', URL))
    assert not isinstance(caught.value, WorkdayUnavailableError)
    assert response.released


@pytest.mark.asyncio
async def test_redirect_to_unrelated_host_and_unknown_page_keep_adapter_status_handling():
    for response in (outage_response(url='https://example.com/error'), outage_response(body='<html>unknown</html>')):
        http = http_client([response])
        received = await http.request('POST', URL, expected_status=tuple(range(100, 600)))
        assert received is response and await received.text() == response.body
        received.release()


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [asyncio.CancelledError(), TimeoutError('private-token')])
async def test_unreadable_outage_page_never_suppresses_errors_or_cancellation(error):
    response = outage_response(error=error)
    http = http_client([response], retries=0)
    with pytest.raises(asyncio.CancelledError if isinstance(error, asyncio.CancelledError) else HttpTimeoutError) as caught:
        await http.request('POST', URL)
    assert not isinstance(caught.value, WorkdayUnavailableError)
    assert response.released and http.request_attempts == 1
    assert 'private-token' not in str(caught.value)
