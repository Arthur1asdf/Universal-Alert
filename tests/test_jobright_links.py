from __future__ import annotations

import asyncio

import pytest
from curl_cffi.requests.headers import Headers

from job_bot.github_feeds import GitHubFeedFetcher, JobObservation
from job_bot.jobright_links import (
    DETAIL_API_BASE, LOGIN_URL, SESSION_CHECK_URL, JobrightLinkResolver,
    _extract_original_url,
)
from job_bot.utils.http import RateLimitError

EMPLOYER = 'https://employer.example.com/jobs/1'


def observation(job_id='job-1'):
    return JobObservation(
        source_id='jobright_internships', source_label='Jobright', source_url='https://jobright.ai',
        external_id=job_id, company='Example Corp', title='Software Engineer Intern',
        locations=['Austin, TX'], application_url=f'https://jobright.ai/jobs/info/{job_id}', track='internship',
    )


def payload(url=EMPLOYER, *, logined=True, apply_link=None):
    return {'success': True, 'result': {'logined': logined, 'jobDetail': {
        'jobResult': {'originalUrl': url, 'applyLink': apply_link}
    }}}


class Response:
    status_code = 200

    def __init__(self, value, *, cookie='new-cookie'):
        self.value = value
        self.headers = Headers([
            ('Set-Cookie', 'unrelated=1; Path=/'),
            ('Set-Cookie', f'SESSION_ID={cookie}; Path=/; HttpOnly; Secure'),
        ])

    def json(self):
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


class Notices:
    def __init__(self):
        self.messages = []

    async def send(self, message):
        self.messages.append(message)
        return True


class Client:
    def __init__(self, *, valid_cookie='cookie', login=None, check=None, details=None):
        self.valid_cookie = valid_cookie
        self.login, self.check, self.details = login, check, details or {}
        self.auth_calls, self.detail_calls = [], []

    async def request(self, method, url, **kwargs):
        self.auth_calls.append((method, url, kwargs))
        await asyncio.sleep(0)
        if url == LOGIN_URL:
            assert method == 'POST'
            result = self.login
            if result is None:
                self.valid_cookie = 'new-cookie'
                result = Response({'success': True})
        else:
            assert (method, url) == ('GET', SESSION_CHECK_URL)
            result = self.check
            if result is None:
                result = Response({'success': True, 'result': {
                    'logined': kwargs['headers']['Cookie'] == f'SESSION_ID={self.valid_cookie}'
                }})
        if isinstance(result, BaseException):
            raise result
        return result

    async def get_json(self, url, *, headers, **kwargs):
        assert url.startswith(DETAIL_API_BASE), 'Must use API, never Next.js'
        job_id = url.removeprefix(DETAIL_API_BASE)
        self.detail_calls.append((job_id, headers, kwargs))
        await asyncio.sleep(0)
        replies = self.details.get(job_id)
        value = (replies.pop(0) if len(replies) > 1 else replies[0]) if replies else payload(
            logined=headers['Cookie'] == f'SESSION_ID={self.valid_cookie}'
        )
        if isinstance(value, BaseException):
            raise value
        return value, {}, 200

    @property
    def logins(self):
        return [call for call in self.auth_calls if call[1] == LOGIN_URL]


def resolver(cookie='cookie', **kwargs):
    return JobrightLinkResolver(cookie, email='account@example.com', password='secret',
                               notifier=kwargs.pop('notifier', Notices()), alert_mention='<@123>',
                               request_interval_seconds=kwargs.pop('request_interval_seconds', 0), **kwargs)


def test_original_url_priority_and_legitimate_workday_url():
    url = 'https://employer.wd1.myworkdayjobs.com/Careers/job/US/Intern_123'
    assert _extract_original_url(payload(url, apply_link=EMPLOYER)) == (url, 'authenticated')
    assert _extract_original_url(payload(None, apply_link=EMPLOYER)) == (EMPLOYER, 'authenticated')
    assert _extract_original_url(payload('https://jobright.ai/jobs/info/1', apply_link=EMPLOYER))[0] == EMPLOYER
    assert _extract_original_url(payload('https://employer.example.com/jobright.ai/job/1'))[0]


@pytest.mark.parametrize('value', [
    None, 'invalid', {}, {'success': False}, {'success': True, 'result': None},
    {'success': True, 'result': {'logined': 'false'}},
    {'success': True, 'result': {'logined': 0}}, {'success': True, 'result': {'logined': True}},
])
def test_malformed_payload_does_not_masquerade_as_expired_session(value):
    assert _extract_original_url(value) == ('', 'unknown')


def test_anonymous_response_cannot_supply_trusted_links():
    assert _extract_original_url(payload(logined=False)) == ('', 'anonymous')


@pytest.mark.asyncio
@pytest.mark.parametrize('url', [
    'https://docs.google.com/forms/d/e/application123/viewform',
    'https://forms.gle/application123',
])
@pytest.mark.parametrize('field', ['originalUrl', 'applyLink'])
async def test_google_forms_resolve_and_cache_without_error_alerts(url, field):
    detail = payload(None)
    detail['result']['jobDetail']['jobResult'][field] = url
    client, links, jobs = Client(details={'job-1': [detail]}), resolver(), [observation()]
    for _ in range(2):
        resolved = await links.resolve(client, jobs)
        assert resolved[0].application_url == url
        assert resolved[0].raw_data['jobright_fallback_url'] == jobs[0].application_url
    assert len(client.detail_calls) == 1
    assert not links._notifier.messages


@pytest.mark.asyncio
async def test_disabled_without_cookie_or_credentials():
    client, jobs = Client(), [observation()]
    assert await JobrightLinkResolver('').resolve(client, jobs) == jobs
    assert not client.auth_calls and not client.detail_calls


@pytest.mark.asyncio
async def test_concurrent_tracks_login_once_and_cache_original_links():
    client, links = Client(), resolver('')
    jobs = [observation(str(i)) for i in range(30)]
    first, second = await asyncio.gather(links.resolve(client, jobs), links.resolve(client, jobs))
    assert len(client.logins) == 1 and len(client.detail_calls) == 30
    assert first == second and all(job.application_url == EMPLOYER for job in first)
    assert all(job.raw_data['jobright_fallback_url'] == jobs[i].application_url for i, job in enumerate(first))
    assert all(job.raw_data['jobright_link_resolved'] for job in first)
    assert not links._notifier.messages
    options = client.logins[0][2]
    assert options['json'] == {'email': 'account@example.com', 'password': 'secret'}
    assert options['retry'] is False and options['include_error_body'] is False
    assert options['allow_redirects'] is False and options['discard_cookies'] is True


@pytest.mark.asyncio
@pytest.mark.parametrize('http_401', [False, True])
async def test_confirmed_expiration_renews_once_then_retries(http_401):
    client = Client(valid_cookie='expired-on-server')
    if http_401:
        client.details['job-1'] = [RuntimeError('GET detail returned 401'), payload()]
    links = resolver('old-cookie')
    jobs = await links.resolve(client, [observation(), observation('job-2')])
    assert all(job.application_url == EMPLOYER for job in jobs)
    assert client.auth_calls[0][1] == SESSION_CHECK_URL and len(client.logins) == 1
    assert all('<@123>' in message for message in links._notifier.messages)
    assert not links.suspended


@pytest.mark.asyncio
async def test_false_signed_out_response_retries_without_login_or_global_pause():
    client, links = Client(details={'job-1': [payload(logined=False), payload()]}), resolver()
    jobs = await links.resolve(client, [observation()] + [observation(str(i)) for i in range(12)])
    assert all(job.application_url == EMPLOYER for job in jobs)
    assert not client.logins and len(client.auth_calls) == 1
    assert len(links._notifier.messages) == 1 and links._auth_retry_after == 0


@pytest.mark.asyncio
async def test_inconsistent_detail_only_defers_that_job(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr('job_bot.jobright_links.time.monotonic', lambda: clock[0])
    client, links = Client(details={'job-1': [payload(logined=False)]}), resolver()
    jobs = [observation(), observation('good')]
    first = await links.resolve(client, jobs)
    assert first[0].application_url == jobs[0].application_url and first[1].application_url == EMPLOYER
    assert not client.logins and not links.suspended
    count = len(client.detail_calls)
    await links.resolve(client, jobs)
    assert len(client.detail_calls) == count
    client.details.clear()
    clock[0] += 301
    assert all(job.application_url == EMPLOYER for job in await links.resolve(client, jobs))
    assert len(links._notifier.messages) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [
    RuntimeError('POST login returned 401: account@example.com secret'),
    Response({'success': False, 'message': 'secret'}), Response(ValueError('secret bad JSON')),
    Response({'success': True}, cookie=''), TimeoutError('secret timeout'),
])
async def test_login_failure_is_redacted_and_recovers_after_cooldown(monkeypatch, caplog, failure):
    clock = [100.0]
    monkeypatch.setattr('job_bot.jobright_links.time.monotonic', lambda: clock[0])
    client, links, jobs = Client(login=failure), resolver(''), [observation()]
    assert await links.resolve(client, jobs) == jobs
    assert await links.resolve(client, jobs) == jobs
    assert len(client.logins) == 1 and len(links._notifier.messages) == 1
    output = caplog.text + '\n'.join(links._notifier.messages)
    assert '<@123>' in output and 'secret' not in output and 'account@example.com' not in output
    clock[0] += 3601
    client.login = None
    assert (await links.resolve(client, jobs))[0].application_url == EMPLOYER


@pytest.mark.asyncio
async def test_unknown_session_check_does_not_trigger_login():
    client = Client(check=Response({'success': True, 'result': {'logined': None}}),
                    details={'job-1': [payload(logined=False)]})
    links = resolver()
    await links.resolve(client, [observation()])
    assert not client.logins and any('session_check_failed' in m for m in links._notifier.messages)


@pytest.mark.asyncio
async def test_rate_limit_retains_cached_links_and_honors_retry_after(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr('job_bot.jobright_links.time.monotonic', lambda: clock[0])
    client, links = Client(), resolver()
    await links.resolve(client, [observation('cached')])
    client.details['limited'] = [RateLimitError(DETAIL_API_BASE, 7200)]
    await links.resolve(client, [observation('limited')])
    count = len(client.detail_calls)
    clock[0] += 3601
    jobs = await links.resolve(client, [observation('cached'), observation('limited')])
    assert jobs[0].application_url == EMPLOYER and len(client.detail_calls) == count
    clock[0] += 3600
    client.details.clear()
    assert (await links.resolve(client, [observation('limited')]))[0].application_url == EMPLOYER
    assert not client.logins


@pytest.mark.asyncio
async def test_transport_failure_recovers_without_restart(monkeypatch):
    real_sleep = asyncio.sleep
    async def no_wait(_delay):
        await real_sleep(0)
    monkeypatch.setattr('job_bot.jobright_links.asyncio.sleep', no_wait)
    clock = [100.0]
    monkeypatch.setattr('job_bot.jobright_links.time.monotonic', lambda: clock[0])
    jobs = [observation(str(i)) for i in range(20)]
    client = Client(details={job.external_id: [RuntimeError('GET detail returned 503')] for job in jobs})
    links = resolver()
    assert await links.resolve(client, jobs) == jobs and links.suspended
    count = len(client.detail_calls)
    await links.resolve(client, jobs)
    assert len(client.detail_calls) == count
    clock[0] += 3601
    client.details.clear()
    assert all(job.application_url == EMPLOYER for job in await links.resolve(client, jobs))
    assert not links.suspended and not client.logins


@pytest.mark.asyncio
@pytest.mark.parametrize('url', [None, '', 'invalid', 'https://jobright.ai/jobs/info/job-1'])
async def test_missing_link_quietly_keeps_jobright_url_and_retries_later(monkeypatch, url):
    clock = [100.0]
    monkeypatch.setattr('job_bot.jobright_links.time.monotonic', lambda: clock[0])
    client, links, jobs = Client(details={'job-1': [payload(url)]}), resolver(), [observation()]
    assert await links.resolve(client, jobs) == jobs
    assert await links.resolve(client, jobs) == jobs
    assert len(client.detail_calls) == 1 and not links._notifier.messages
    clock[0] += 301
    assert await links.resolve(client, jobs) == jobs
    assert len(client.detail_calls) == 2 and not links._notifier.messages
    client.details.clear()
    clock[0] += 301
    assert (await links.resolve(client, jobs))[0].application_url == EMPLOYER
    assert not client.auth_calls and not links._notifier.messages


@pytest.mark.asyncio
async def test_missing_links_do_not_escalate_other_failures_or_discard_cached_links():
    from job_bot.jobright_links import FAILURE_STREAK_LIMIT

    jobs = [observation(f'missing-{i}') for i in range(FAILURE_STREAK_LIMIT + 1)]
    client = Client(details={job.external_id: [payload(None)] for job in jobs})
    links = resolver()
    cached = await links.resolve(client, [observation('cached')])
    assert await links.resolve(client, [observation('cached'), *jobs]) == [*cached, *jobs]
    assert not links._notifier.messages and not links.suspended

    client.details['malformed'] = [{'success': False}]
    failed_job = [observation('malformed')]
    assert await links.resolve(client, failed_job) == failed_job
    assert len(links._notifier.messages) == 1
    message = links._notifier.messages[0]
    assert 'unreadable_payload' in message and '<@123>' in message
    assert 'consecutive_failures=1' in message
    assert 'missing_employer_url' not in message and not links.suspended


@pytest.mark.asyncio
@pytest.mark.parametrize('at_login', [False, True])
async def test_cancellation_propagates_without_alert(at_login):
    client = Client(login=asyncio.CancelledError() if at_login else None,
                    details={} if at_login else {'job-1': [asyncio.CancelledError()]})
    links = resolver('' if at_login else 'cookie')
    with pytest.raises(asyncio.CancelledError):
        await links.resolve(client, [observation()])
    assert links._notifier.messages == []


@pytest.mark.asyncio
async def test_bad_json_is_reported_without_reauthentication():
    client, links = Client(details={'job-1': [ValueError('bad JSON')]}), resolver()
    await links.resolve(client, [observation()])
    assert len(links._notifier.messages) == 1 and 'ValueError' in links._notifier.messages[0]
    assert not client.auth_calls


@pytest.mark.asyncio
async def test_proxy_applies_to_login_verification_and_details():
    proxy = {'proxy': 'http://proxy.example.com:8080', 'proxy_auth': ('user', 'proxy-secret')}
    links, client = resolver('', request_kwargs=lambda: proxy), Client()
    await links.resolve(client, [observation()])
    assert all(call[2]['proxy_auth'] == proxy['proxy_auth'] for call in client.auth_calls)
    assert client.detail_calls[0][2]['proxy_auth'] == proxy['proxy_auth']
    assert links._egress_label() == 'proxy.example.com:8080'


@pytest.mark.parametrize("environment,expected", [
    ("prod", "prod"), (" PROD ", "prod"), ("arthur_dev", "dev"),
    ("staging", "dev"), ("", "dev"), (None, "dev"),
])
def test_fetcher_reads_account_settings_for_selected_environment(monkeypatch, environment, expected):
    monkeypatch.delenv("BOT_ENV", raising=False)
    if environment is not None:
        monkeypatch.setenv("BOT_ENV", environment)
    for suffix, account in [("", "prod"), ("_DEV", "dev")]:
        monkeypatch.setenv(f"JOBRIGHT_EMAIL{suffix}", f"{account}@example.com")
        monkeypatch.setenv(f"JOBRIGHT_PASSWORD{suffix}", f" {account}-password ")
        monkeypatch.setenv(f"JOBRIGHT_SESSION_ID{suffix}", f"{account}-session")
    fetcher = GitHubFeedFetcher(jobright_notifier=Notices())
    links = fetcher._jobright_links
    assert links.enabled
    assert links._email == f"{expected}@example.com"
    assert links._password == f" {expected}-password "
    assert links._session_id == f"{expected}-session"


@pytest.mark.parametrize("environment,selected,other", [("prod", "", "_DEV"), ("arthur_dev", "_DEV", "")])
@pytest.mark.parametrize("missing", [False, True])
def test_missing_account_or_session_never_falls_back(monkeypatch, environment, selected, other, missing):
    monkeypatch.setenv("BOT_ENV", environment)
    for key in ("JOBRIGHT_EMAIL", "JOBRIGHT_PASSWORD", "JOBRIGHT_SESSION_ID"):
        monkeypatch.setenv(key + other, "other-account-secret")
        if missing:
            monkeypatch.delenv(key + selected, raising=False)
        else:
            monkeypatch.setenv(key + selected, "")
    links = GitHubFeedFetcher(jobright_notifier=Notices())._jobright_links
    assert not links.enabled
    assert links._session_id == links._email == links._password == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("environment,suffix", [("prod", ""), ("arthur_dev", "_DEV")])
async def test_selected_account_logs_in_without_manual_session(monkeypatch, environment, suffix):
    monkeypatch.setenv("BOT_ENV", environment)
    monkeypatch.setenv("JOBRIGHT_EMAIL" + suffix, "account@example.com")
    monkeypatch.setenv("JOBRIGHT_PASSWORD" + suffix, "account-password")
    monkeypatch.setenv("JOBRIGHT_SESSION_ID" + suffix, "")
    links = GitHubFeedFetcher(jobright_notifier=Notices())._jobright_links
    client = Client()
    jobs = await links.resolve(client, [observation()])
    assert jobs[0].application_url == EMPLOYER
    login = next(call for call in client.auth_calls if call[1] == LOGIN_URL)
    assert login[2]["json"] == {"email": "account@example.com", "password": "account-password"}
    assert links._session_id == "new-cookie"


@pytest.mark.asyncio
async def test_requests_are_spaced_even_when_multiple_jobs_are_pending(monkeypatch):
    clock, waits = [100.0], []
    real_sleep = asyncio.sleep
    async def advance(delay):
        waits.append(delay)
        clock[0] += delay
        await real_sleep(0)
    monkeypatch.setattr('job_bot.jobright_links.time.monotonic', lambda: clock[0])
    monkeypatch.setattr('job_bot.jobright_links.asyncio.sleep', advance)
    links = resolver(request_interval_seconds=1)
    jobs = await links.resolve(Client(), [observation(str(i)) for i in range(3)])
    assert all(job.application_url == EMPLOYER for job in jobs)
    assert [delay for delay in waits if delay > 0] == [1, 1]


@pytest.mark.asyncio
async def test_failure_limit_stops_queued_requests_before_notifying_pause(monkeypatch):
    from job_bot.jobright_links import FAILURE_STREAK_LIMIT
    real_sleep = asyncio.sleep

    async def immediate_sleep(delay):
        await real_sleep(0)

    class SlowNotices(Notices):
        async def send(self, message):
            # Discord notifications yield; queued workers must not start while
            # the final failure is being recorded and the cooldown is set.
            await real_sleep(0)
            return await super().send(message)

    monkeypatch.setattr('job_bot.jobright_links.asyncio.sleep', immediate_sleep)
    jobs = [observation(f'job-{i:02}') for i in range(12)]
    http = Client(details={j.external_id: [RuntimeError('GET detail returned 500')] for j in jobs})
    links = resolver(notifier=SlowNotices())
    assert await links.resolve(http, jobs) == jobs
    assert links.suspended
    assert len(http.detail_calls) == FAILURE_STREAK_LIMIT
    assert sum('paused for an hour' in m for m in links._notifier.messages) == 1
    assert await links.resolve(http, jobs) == jobs
    assert len(http.detail_calls) == FAILURE_STREAK_LIMIT
