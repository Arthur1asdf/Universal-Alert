"""Live eBay Phenom/RippleMatch fixtures; mutations and hardware examples are synthetic."""
import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.ebay import EbaySource, EbayResponseError, PHENOM, RIPPLE, US
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/ebay_jobs.json').read_text())


def student(key='7b3baea4', **changes):
    d = payload()['ripple_details'][key]
    d['overview']['deadline'] = None  # Synthetic open-ended clock-independent fixture.
    d.update(changes)
    return d


def row(d):
    return dict(public_id=d['publicId'], name=d['overview']['name'], job_type=d['overview']['jobType'],
                event_mode=False, role_locations=d['roleLocationsList']['locations'])


def phenom(**changes):
    d = payload()['phenom_details']['R0075757']
    d.update(changes)
    return d


def client(students=None, main=None, *, mutate=None, failure=None):
    data = payload()
    if students is not None:
        data['ripple_rows'] = [row(d) for d in students]
        data['ripple_details'] = {d['publicId']: d for d in students}
    else:
        # Deadline behavior has a separate deterministic regression.
        for d in data['ripple_details'].values():
            d['overview']['deadline'] = None
    if main is not None:
        data['phenom_rows'] = main
        data['phenom_details'] = {d['jobId']: d for d in main}
    async def request(method, url, **kwargs):
        if failure:
            raise failure
        if url == PHENOM and kwargs['json']['ddoKey'] == 'refineSearch':
            p = kwargs['json']; rows = data['phenom_rows']
            jobs = deepcopy(rows[p['from']:p['from']+p['size']])
            result = {'refineSearch': {'status': 200, 'hits': len(jobs), 'totalHits': len(rows),
                      'data': {'jobs': jobs, 'ui_selections': {'country': [US]}}}}
        elif url == PHENOM:
            result = {'jobDetail': {'status': 200, 'data': {'job': deepcopy(data['phenom_details'][kwargs['json']['jobId']])}}}
        elif url == RIPPLE + '/public/roles/865':
            result = deepcopy(data['ripple_rows'])
        else:
            result = deepcopy(data['ripple_details'][url.rsplit('/', 1)[-1]])
        result = mutate(method, url, kwargs, result) if mutate else result
        if isinstance(result, Exception):
            raise result
        status, body, mime = result if isinstance(result, tuple) else (200, json.dumps(result), 'application/json')
        response = SimpleNamespace(status=status, headers={'Content-Type': mime, 'Set-Cookie': 'private-token', 'Retry-After': '7200'}, text=AsyncMock(return_value=body))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, key): return getattr(response, key)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request), _timeout_seconds=30)


@pytest.mark.asyncio
async def test_live_inventory_both_tracks_dates_and_privacy():
    http = client()
    result = await create_company_source('ebay', http).fetch()
    assert result.pages_checked == 16 and result.rejected == 84
    assert [(o.external_id, o.track, o.posted_date) for o in result.observations] == [
        ('ripplematch/7b3baea4', 'internship', '2026-10-15'),
        ('ripplematch/20f54c3a', 'new_grad', '2026-10-08')]
    assert result.observations[0].locations == ['San Jose, CA, USA']
    assert result.observations[1].application_url == 'https://app.ripplematch.com/v2/public/job/20f54c3a'
    assert all(o.company == 'eBay' and o.source_ref.startswith('ebay/') for o in result.observations)
    calls = http.request.await_args_list
    assert calls[0].kwargs['json'] == EbaySource.search_body(0)
    assert calls[-3].args == ('GET', RIPPLE + '/public/roles/865')
    assert all(c.kwargs['headers'] == {'Accept': 'application/json'} for c in calls)
    assert result.content_sha == (await EbaySource(client()).fetch()).content_sha
    def private(method, url, kwargs, d):
        if isinstance(d, dict):
            d['studentProfileInformation'] = {'email': 'private-token'}
            d['applicationQuestions'] = ['private-token']
            if 'roleDescription' in d:
                d['roleDescription'] += '<script>private-token</script>'
        return d
    changed = await EbaySource(client(mutate=private)).fetch()
    assert changed.content_sha == result.content_sha
    assert 'private-token' not in json.dumps([o.raw_data for o in changed.observations])


@pytest.mark.asyncio
async def test_full_pagination_and_empty(monkeypatch):
    monkeypatch.setattr(EbaySource, 'page_size', 20)
    http = client()
    result = await EbaySource(http).fetch()
    searches = [c.kwargs['json'] for c in http.request.await_args_list if c.args[1] == PHENOM and c.kwargs['json']['ddoKey'] == 'refineSearch']
    assert [p['from'] for p in searches] == [0, 20, 40, 60, 80, 82]
    assert result.pages_checked == 20 and len(result.observations) == 2
    empty = await EbaySource(client([], [])).fetch()
    assert empty.pages_checked == 2 and empty.rejected == 0 and not empty.observations


@pytest.mark.asyncio
@pytest.mark.parametrize('title,description,expected', [
    ('Software Engineering Intern', 'Currently enrolled in a Computer Science degree.', 'internship'),
    ('Electrical Engineering Intern', 'Currently pursuing a degree in Electrical Engineering.', 'internship'),
    ('Software Engineer', 'Minimum Qualifications\nBachelor degree. 0-2 years of professional experience.', 'new_grad'),
    ('Software Engineer New Grad', 'Masters degree or 3 years of industry experience.', 'new_grad'),
    ('Software Engineer New Grad', '2 years of academic experience.\nPreferred Qualifications\n4 years of professional experience.', 'new_grad'),
    ('Software Engineer New Grad', 'Not open to new grads.', None),
    ('Software Engineer Early Career', '3 years of professional experience required.', None),
    ('Software Engineer New Grad', 'Three years of professional experience required.', None),
    ('Software Engineer New Grad', '4 or more years of professional experience.', None),
    ('Software Engineer', 'We mentor new graduates. Bachelor degree required.', None),
    ('Software Engineer', 'Minimum Qualifications\nBachelor degree.\nPreferred Qualifications\nRecent graduates.', None),
    ('Senior Software Engineer New Grad', 'Bachelor degree.', None),
    ('Marketing Intern', 'Currently enrolled in a degree.', None),
    ('Software Engineering Intern', 'For high school students.', None),
])
async def test_synthetic_phenom_eligibility(title, description, expected):
    d = phenom(title=title, description=description)
    result = await EbaySource(client([], [d])).fetch()
    assert [o.track for o in result.observations] == ([expected] if expected else [])
    if expected:
        o = result.observations[0]
        assert o.external_id == 'phenom/R0075757'
        assert o.posted_date.startswith('2026-09-03')
        assert o.locations == ['Austin, Texas, United States']
        assert o.application_url.endswith('_R0075757')


@pytest.mark.asyncio
async def test_country_multilocation_availability_and_dates():
    d = phenom(title='Software Engineer New Grad', description='Bachelor degree for recent graduates.',
        multi_location=[{'country': 'Canada', 'location': 'Toronto, Ontario'}, {'country': US, 'location': 'Austin, Texas'},
                        {'country': US, 'location': 'London, United Kingdom'}])
    result = await EbaySource(client([], [d])).fetch()
    assert result.observations[0].locations == ['Austin, Texas, United States']
    d['jobVisibility'] = ['internal']
    assert not (await EbaySource(client([], [d])).fetch()).observations
    for flag in ['isDisabledRole', 'cbpLinksDisabled', 'trackingLinksDisabled']:
        assert not (await EbaySource(client([student(**{flag: True})], [])).fetch()).observations
    old = student(); old['overview']['deadline'] = 'Thu, 01 Oct 2026 00:00:00 GMT'
    assert not (await EbaySource(client([old], [])).fetch()).observations
    foreign = student(); foreign['roleLocationsList']['locations'] = [{'city': 'London, UK'}]
    assert not (await EbaySource(client([foreign], [])).fetch()).observations


@pytest.mark.asyncio
@pytest.mark.parametrize('target', ['search', 'main_detail', 'students', 'student_detail'])
@pytest.mark.parametrize('response', [(200, '', 'application/json'), (200, '<html>private-token</html>', 'text/html'),
                                     (200, '{private-token', 'application/json'), (403, 'private-token', 'text/html'),
                                     OSError('private-token'), TimeoutError('private-token')])
async def test_http_decode_failure_reaches_operator(config_factory, target, response):
    def mutate(method, url, kwargs, d):
        current = ('search' if kwargs.get('json', {}).get('ddoKey') == 'refineSearch' else 'main_detail') if url == PHENOM else ('students' if '/public/roles/' in url else 'student_detail')
        return response if current == target else d
    with pytest.raises(EbayResponseError) as caught:
        await EbaySource(client(mutate=mutate)).fetch()
    sent = await operator_output(config_factory(), caught.value)
    text = sent['attachment']
    for term in ['company_api_ebay', 'Expected:', 'Received:', 'Impact:', 'Next:', 'Cause:', 'request_elapsed_seconds', 'source_elapsed_seconds', 'timeout_total_seconds', 'body_kind', 'status']:
        assert term in text
    assert 'private-token' not in json.dumps(sent)
    assert sent['mention'] == '<@261567689770795009>'


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['overlap', 'duplicate', 'id', 'filter', 'main_identity', 'url',
                                  'student_identity', 'student_locations', 'student_date', 'student_flags', 'student_schema', 'student_duplicate', 'main_schema', 'limit'])
async def test_schema_pagination_failures_reach_operator_without_partial_ingestion(config_factory, monkeypatch, fault):
    monkeypatch.setattr(EbaySource, 'page_size', 20)
    if fault == 'limit': monkeypatch.setattr(EbaySource, 'max_pages', 1)
    first = payload()['phenom_rows'][0]
    def mutate(method, url, kwargs, d):
        p = kwargs.get('json', {})
        if p.get('ddoKey') == 'refineSearch':
            result = d['refineSearch']; rows = result['data']['jobs']
            if fault == 'total' and p['from'] == 20: result['totalHits'] += 1
            if fault == 'overlap' and p['from'] == 20:
                rows[0] = dict(first); rows[0]['title'] = 'Changed'
            if fault == 'duplicate' and len(rows) > 1:
                rows[1] = dict(rows[0]); rows[1]['title'] = 'Changed'
            if fault == 'short': rows.pop(); result['hits'] -= 1
            if fault == 'id' and rows: rows[0]['jobId'] = 'private-token'
            if fault == 'filter': result['data']['ui_selections'] = {}
            if fault == 'url' and rows: rows[0]['applyUrl'] = 'https://evil.invalid/private-token'
        if p.get('ddoKey') == 'jobDetail':
            if fault == 'main_identity': d['jobDetail']['data']['job']['title'] = 'private-token'
            if fault == 'main_schema': d['jobDetail']['data']['job']['multi_location'] = None
        if url.endswith('/public/roles/865'):
            if fault == 'student_schema': return {'error': 'private-token'}
            if fault == 'student_duplicate': d.append(d[0])
        # Fail after the first eligible student detail; the earlier result must not escape.
        if url.endswith('/20f54c3a'):
            if fault == 'student_identity': d['publicId'] = 'private-token'
            if fault == 'student_locations': d['roleLocationsList']['locations'] = [{'city': 'London, UK'}]
            if fault == 'student_date': d['overview']['datePosted'] = 'private-token'
            if fault == 'student_flags': del d['isDisabledRole']
        return d
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    config = config_factory(); db = Database(config.sqlite_db_path)
    await db.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
        if fault in {'id', 'url', 'main_identity', 'main_schema', 'student_identity', 'student_locations', 'student_date', 'student_flags'}:
            result = await EbaySource(client(mutate=mutate)).fetch()
            assert result.rejected > 0
            return
        with pytest.raises(EbayResponseError) as caught:
            await runner.run('ebay', client(mutate=mutate))
        pipeline.ingest_observations.assert_not_awaited()
        sent = await operator_output(config, caught.value)
        for term in ['Expected:', 'Received:', 'Impact:', 'Next:', 'company_api_ebay', 'page_limit', 'requests']:
            assert term in sent['attachment']
        assert 'private-token' not in json.dumps(sent)
        assert await db.get_delivery_counts() == {}
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_runner_defers_anonymous_rate_limits_across_restart_then_resets(config_factory):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline

    config = config_factory()
    config.request_retries = 1
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    def runner():
        return CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    http = client([], [], mutate=lambda *args: (429, 'private-token', 'text/plain'))
    try:
        first = await runner().run('ebay', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(EbaySource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('ebay', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(EbaySource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=EbaySource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('ebay', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('ebay', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(EbaySource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=EbaySource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('ebay', client([], []))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(EbaySource.source_id))['status'] == 'success'
        again = await runner().run('ebay', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(EbaySource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_ebay_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('POST', PHENOM,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(PHENOM, 7200, method='POST', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('POST', PHENOM, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await EbaySource(http).fetch()
    assert caught.value is error
    sent = await operator_output(config_factory(), error)
    for text in ('page=1', 'country=United_States_of_America', 'request_elapsed_seconds', 'timeout_total_seconds',
                 'partial observations', 'No adapter retry'):
        assert text in sent['attachment']
    if failure.endswith('timeout'):
        for text in ('Client-side timeout', '61.25s', '30.00s', 'total=30s'):
            assert text in sent['attachment']
        assert error.http_diagnostics['attempts'] == 2
        if failure == 'body_timeout':
            assert 'HTTP 200 headers received; response body incomplete' in sent['attachment']
            assert 'No body-read retry' in sent['attachment']
    elif failure == 'http_504':
        assert 'Service returned HTTP 504' in sent['attachment'] and 'Client-side timeout' not in sent['attachment']
    else:
        assert error.retry_after_seconds == 7200 and '7200' in sent['attachment']
    http.request.assert_awaited_once()


@pytest.mark.parametrize('url', [
    'http://ebay.wd5.myworkdayjobs.com/apply/job/Austin/Role_R0075757',
    'https://user:private-token@ebay.wd5.myworkdayjobs.com/apply/job/Austin/Role_R0075757',
    'https://ebay.wd5.myworkdayjobs.com:444/apply/job/Austin/Role_R0075757',
    'https://ebay.wd5.myworkdayjobs.com.evil.invalid/apply/job/Austin/Role_R0075757',
    'https://ebay.wd5.myworkdayjobs.com/apply/job/Austin/Role_R0000001',
])
def test_unsafe_or_wrong_identity_application_links(url):
    assert EbaySource.application_url(phenom(applyUrl=url)) == ''


@pytest.mark.asyncio
@pytest.mark.parametrize('limit', ['max_details', 'max_student_roles'])
async def test_candidate_limits_fail_closed_with_operator_evidence(config_factory, monkeypatch, limit):
    monkeypatch.setattr(EbaySource, limit, 0)
    with pytest.raises(EbayResponseError) as error:
        await EbaySource(client()).fetch()
    sent = await operator_output(config_factory(), error.value)
    assert 'Expected:' in sent['attachment'] and 'Received:' in sent['attachment']
    assert 'partial observations' in sent['attachment'] and 'limit' in sent['attachment']


@pytest.mark.asyncio
async def test_structured_internship_does_not_override_graduate_title():
    d = student()
    d['overview']['name'] = 'Software Engineer New Grad'
    assert not (await EbaySource(client([d], [])).fetch()).observations


@pytest.mark.asyncio
async def test_ripple_tls_context_is_scoped_and_reused():
    import ssl
    http = client()
    source = EbaySource(http)
    await source.fetch()
    ripple_calls = [c for c in http.request.await_args_list if c.args[1].startswith(RIPPLE + '/')]
    assert len(ripple_calls) == 3
    context = source.ripple_ssl_context
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    assert not context.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN
    assert all(c.kwargs['ssl'] is context for c in ripple_calls)
    assert all('ssl' not in c.kwargs for c in http.request.await_args_list if c.args[1] == PHENOM)


@pytest.mark.asyncio
async def test_ripple_tls_setup_failure_reaches_operator(config_factory, monkeypatch):
    from job_bot.company_sources.companies import ebay
    def broken_context():
        raise OSError('private-token')
    monkeypatch.setattr(ebay.ssl, 'create_default_context', broken_context)
    http = client()
    with pytest.raises(EbayResponseError) as caught:
        await EbaySource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    for term in ('TLS context setup', 'certifi roots', 'bundled Sectigo PEM', 'RippleMatch role list', 'Impact:', 'Next:', 'Cause:', 'source_elapsed_seconds',
                 'request_elapsed_seconds', 'status', 'neither inventory emits partial observations'):
        assert term in sent['attachment']
    assert 'private-token' not in json.dumps(sent)
    assert all(call.args[1] == PHENOM for call in http.request.await_args_list)


@pytest.mark.parametrize('trusted', [False, True])
def test_ripple_tls_rejects_untrusted_certificates_and_wrong_hostnames(tmp_path, trusted):
    """Real in-memory TLS handshake; no external service or socket required."""
    import shutil
    import ssl
    import subprocess
    openssl = shutil.which('openssl')
    if openssl is None:
        pytest.skip('openssl is required to generate a temporary test certificate')
    cert, key = tmp_path / 'cert.pem', tmp_path / 'key.pem'
    subprocess.run([openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
        '-keyout', str(key), '-out', str(cert), '-days', '1', '-subj', '/CN=localhost',
        '-addext', 'subjectAltName=DNS:localhost'], check=True, capture_output=True)
    context = EbaySource(client()).ripple_ssl_context
    if trusted:
        context.load_verify_locations(cafile=str(cert))
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(str(cert), str(key))
    incoming, outgoing, server_in, server_out = [ssl.MemoryBIO() for _ in range(4)]
    peer = context.wrap_bio(incoming, outgoing, server_hostname='wrong.invalid' if trusted else 'localhost')
    server = server_context.wrap_bio(server_in, server_out, server_side=True)
    with pytest.raises(ssl.SSLCertVerificationError) as caught:
        for _ in range(10):
            try:
                peer.do_handshake()
            except ssl.SSLWantReadError:
                pass
            server_in.write(outgoing.read())
            try:
                server.do_handshake()
            except ssl.SSLWantReadError:
                pass
            incoming.write(server_out.read())
    assert caught.value.verify_code == (62 if trusted else 18)


@pytest.mark.asyncio
async def test_ripple_certificate_failure_still_stops_snapshot(config_factory):
    import aiohttp
    import ssl
    from job_bot.utils.http import AsyncHttpClient, HttpResponseError
    transport = AsyncHttpClient(timeout_seconds=20, retries=0, user_agent='test')
    certificate_error = aiohttp.ClientConnectorCertificateError(
        SimpleNamespace(host='app.ripplematch.com', port=443, ssl=True),
        ssl.SSLCertVerificationError(1, 'private-token'))
    transport._session = SimpleNamespace(request=AsyncMock(side_effect=certificate_error))
    http = client()
    original = http.request.side_effect
    async def request(method, url, **kwargs):
        if url.startswith(RIPPLE + '/'):
            return await transport.request(method, url, **kwargs)
        return await original(method, url, **kwargs)
    http.request.side_effect = request
    with pytest.raises(HttpResponseError) as caught:
        await EbaySource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    for term in ('ClientConnectorCertificateError', 'RippleMatch role list', 'attempts=1',
                 'timeout_total_seconds', 'request_elapsed_seconds', 'status',
                 'neither inventory emits partial observations', 'No adapter retry', 'next scheduled source poll'):
        assert term in sent['attachment']
    assert 'private-token' not in json.dumps(sent)
    transport._session.request.assert_awaited_once()
