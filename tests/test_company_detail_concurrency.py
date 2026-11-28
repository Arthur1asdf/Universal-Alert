"""Exercise bounded detail requests through real adapters, ingestion and operator output."""
from __future__ import annotations

import asyncio
import importlib
import json
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.concurrency import detail_batches, request_counts
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.utils.http import AsyncHttpClient, RateLimitError
from test_riot_company_source import operator_output

SOURCES = ('walmart', 'leidos', 'blueorigin', 'visa', 'verizon', 'boozallen', 'f5', 'axiomspace', 'uber', 'abbott')


def case(name, count=9):
    module = importlib.import_module(f'test_{name}_company_source')
    if name == 'leidos':
        original = json.dumps(module.record())
        records = [json.loads(original.replace('R-00193933', f'R-{90000+i:08d}')) for i in range(count)]
    elif name in ('walmart', 'blueorigin', 'visa', 'verizon', 'boozallen', 'f5', 'axiomspace'):
        records = [module.clone(90000+i) for i in range(count)]
    elif name == 'uber':
        records = [module.intern(Id=str(90000+i)) for i in range(count)]
    else:
        original = module.job()
        records = [module.job(jobId=str(90000+i), applyUrl=original['applyUrl'].replace(original['jobId'], str(90000+i))) for i in range(count)]
    if name == 'abbott':
        factory = lambda: module.client(records, {row['jobId']: row for row in records})
    else:
        factory = lambda: module.client(records)
    return COMPANY_SOURCE_REGISTRY[name], factory


class ControlledDetails:
    """Hold response bodies open, making overlap and cancellation observable."""
    def __init__(self, name, http, count, *, fail=None, fail_at=7):
        self.started = [asyncio.Event() for _ in range(count)]
        self.release = [asyncio.Event() for _ in range(count)]
        self.finished = [asyncio.Event() for _ in range(count)]
        self.active, self.closed, self.completed = set(), set(), []
        self.peak = self.calls = 0
        self.fail = fail
        self.fail_at = fail_at
        http.request_count = http.request_attempts = http.retry_attempts = 0
        request = http.request.side_effect

        async def send(method, endpoint, **kwargs):
            http.request_count += 1
            http.request_attempts += 1
            reply = await request(method, endpoint, **kwargs)
            is_detail = (method == 'GET' if name in ('walmart', 'blueorigin', 'visa', 'verizon', 'boozallen', 'f5', 'axiomspace')
                         else 'recruitingCEJobRequisitionDetails' in endpoint if name == 'uber'
                         else kwargs.get('json', {}).get('ddoKey') == 'jobDetail' if name == 'abbott'
                         else False)
            if not is_detail:
                return reply
            index = self.calls
            self.calls += 1
            controller = self

            class Response:
                _job_bot_request_context = (method, endpoint, 0, None, SimpleNamespace(attempts=1, retries=0))

                def __getattr__(self, key):
                    return getattr(reply, key)

                async def __aenter__(self):
                    await reply.__aenter__()
                    return self

                async def __aexit__(self, *args):
                    await reply.__aexit__(*args)
                    controller.closed.add(index)

                async def text(self):
                    return await controller.read(index, reply.text, endpoint)

            return Response()

        http.request.side_effect = send
        if name == 'leidos':
            get_text = http.get_text.side_effect

            async def get(endpoint, **kwargs):
                http.request_count += 1
                http.request_attempts += 1
                index = self.calls
                self.calls += 1
                async def body():
                    return await get_text(endpoint, **kwargs)
                try:
                    return await self.read(index, body, endpoint, tuple_body=True)
                finally:
                    self.closed.add(index)
            http.get_text.side_effect = get

    async def read(self, index, read, endpoint, *, tuple_body=False):
        self.active.add(index)
        self.peak = max(self.peak, len(self.active))
        self.started[index].set()
        try:
            await self.release[index].wait()
            if self.fail and index == self.fail_at:
                if self.fail == 'rate_limit':
                    raise RateLimitError(endpoint, 7200)
                if self.fail == 'json':
                    return ('private-token', {'Content-Type': 'application/json'}, 200) if tuple_body else 'private-token'
            result = await read()
            self.completed.append(index)
            return result
        finally:
            self.active.remove(index)
            self.finished[index].set()


@pytest.mark.asyncio
@pytest.mark.parametrize('name', SOURCES)
async def test_overlapping_details_keep_serial_observations_hash_and_request_counts(name):
    cls, factory = case(name)
    width = cls.detail_concurrency
    serial = cls(factory())
    serial.detail_concurrency = 1
    expected = await serial.fetch()
    assert len(expected.observations) == 9
    http = factory()
    control = ControlledDetails(name, http, 9)
    task = asyncio.create_task(cls(http).fetch())
    try:
        for start in range(0, 9, width):
            batch = list(range(start, min(start+width, 9)))
            await asyncio.wait_for(asyncio.gather(*(control.started[i].wait() for i in batch)), 3)
            assert control.active == set(batch)
            assert not any(event.is_set() for event in control.started[start+width:])
            for i in reversed(batch):
                control.release[i].set()
                await asyncio.wait_for(control.finished[i].wait(), 3)
        actual = await asyncio.wait_for(task, 3)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert control.peak == width and not control.active
    assert control.completed == [i for start in range(0, 9, width) for i in reversed(range(start, min(start+width, 9)))]
    assert control.closed == set(range(9))
    assert asdict(actual) == asdict(expected)
    assert actual.pages_checked == http.request_attempts


@pytest.mark.asyncio
@pytest.mark.parametrize('name', SOURCES)
@pytest.mark.parametrize('failure', ['json', 'rate_limit', 'cancel'])
async def test_failed_second_batch_drains_bodies_without_ingesting_partial_snapshot(name, failure, config_factory):
    width = COMPANY_SOURCE_REGISTRY[name].detail_concurrency
    cls, factory = case(name, count=2*width+1)
    http = factory()
    control = ControlledDetails(name, http, 2*width+1, fail=failure, fail_at=2*width-1)
    for event in control.release[:width]:
        event.set()
    config = config_factory()
    config.request_retries = 0
    database = Database(config.sqlite_db_path)
    await database.initialize()
    publisher = SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0)))
    pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    task = asyncio.create_task(runner.run(name, http))
    try:
        await asyncio.wait_for(asyncio.gather(*(control.started[i].wait() for i in range(width, 2*width))), 3)
        if failure == 'cancel':
            task.cancel()
        else:
            control.release[2*width-1].set()
        expected = asyncio.CancelledError if failure == 'cancel' else RateLimitError if failure == 'rate_limit' else ValueError
        with pytest.raises(expected) as caught:
            await asyncio.wait_for(task, 3)
        assert control.calls == 2*width and not control.started[2*width].is_set()
        assert not control.active and control.closed == set(range(2*width))
        assert await database.get_delivery_counts() == {}
        state = await database.get_feed_state(cls.source_id)
        assert not state or not state['baseline_complete']
        publisher.publish_pending.assert_not_awaited()
        if failure == 'cancel':
            return
        assert caught.value.scrape_stats.observations == caught.value.scrape_stats.canonical_created == 0
        rendered = await operator_output(config, caught.value)
        output = rendered['attachment'] + rendered['embed']
        for value in (cls.source_id, f'detail_concurrency={width}', 'detail_batch=2', f'batch_requests={width}',
                      f'batch_cancelled={width-1}', 'batch_failed=1', 'no later detail batch or partial snapshot', 'Next:', 'observations=0'):
            assert value in output
        assert 'private-token' not in output
        if failure == 'rate_limit':
            assert '7200' in output
        elif name in ('walmart', 'blueorigin', 'visa', 'verizon', 'boozallen', 'f5', 'axiomspace'):
            assert caught.value.alert_metrics['request_attempts'] == 1
            assert caught.value.alert_metrics['retry_attempts'] == 0
        elif name == 'abbott':
            assert caught.value.alert_metrics['request_network_attempts'] == 1
            assert caught.value.alert_metrics['request_transport_retries'] == 0
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await database.close()


@pytest.mark.asyncio
async def test_longest_observed_cooldown_wins_over_sibling_error():
    errors = [ValueError('invalid envelope'), RateLimitError('https://example.com/jobs/1', 3600),
              RateLimitError('https://example.com/jobs/2', 7200)]
    async def fail(error):
        raise error
    with pytest.raises(RateLimitError) as caught:
        async for _ in detail_batches(errors, fail, limit=4):
            pytest.fail('Failed batch must not yield results')
    assert caught.value is errors[2]
    assert caught.value.alert_metrics['batch_requests'] == 3


@pytest.mark.asyncio
async def test_response_owned_attempt_counts_exclude_concurrent_siblings(monkeypatch):
    from test_company_http_recovery import Response
    retry_wait, release_retry = asyncio.Event(), asyncio.Event()
    async def pause(_):
        retry_wait.set()
        await release_retry.wait()
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': pause})))
    calls = {}
    async def request(method, url, **kwargs):
        calls[url] = calls.get(url, 0) + 1
        return Response('{}', status=503 if url.endswith('/retry') and calls[url] == 1 else 200)
    http = AsyncHttpClient(timeout_seconds=20, retries=1, user_agent='test')
    http._session = SimpleNamespace(request=request)
    slow = asyncio.create_task(http.request('GET', 'https://example.com/retry'))
    try:
        await asyncio.wait_for(retry_wait.wait(), 3)
        fast = await http.request('GET', 'https://example.com/fast')
        release_retry.set()
        recovered = await asyncio.wait_for(slow, 3)
        before = {'request_attempts': 0, 'retry_attempts': 0}
        assert request_counts(http, before, fast, concurrent=True) == {'request_attempts': 1, 'retry_attempts': 0}
        assert request_counts(http, before, recovered, concurrent=True) == {'request_attempts': 2, 'retry_attempts': 1}
        assert http.request_attempts == 3 and http.retry_attempts == 1
        fast.release()
        recovered.release()
    finally:
        slow.cancel()
        await asyncio.gather(slow, return_exceptions=True)


def test_unavailable_request_counts_do_not_borrow_sibling_activity():
    client = SimpleNamespace(request_attempts=9, retry_attempts=3)
    before = {'request_attempts': 1, 'retry_attempts': 0}
    assert all('unavailable' in value for value in request_counts(client, before, None, concurrent=True).values())
    assert request_counts(client, before, None, concurrent=False) == {'request_attempts': 8, 'retry_attempts': 3}


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['leidos', 'abbott'])
async def test_candidate_bound_failure_reports_counts_before_any_details(name, config_factory):
    cls, factory = case(name)
    http = factory()
    control = ControlledDetails(name, http, 9)
    source = cls(http)
    source.max_details = 1
    with pytest.raises(ValueError) as caught:
        await source.fetch()
    assert control.calls == 0
    rendered = await operator_output(config_factory(), caught.value)
    output = rendered['attachment'] + rendered['embed']
    for value in (cls.source_id, 'candidates=9', 'detail_requests', 'search_requests', 'unavailable', 'no partial', 'Next:'):
        assert value.casefold() in output.casefold()


@pytest.mark.asyncio
@pytest.mark.parametrize('sibling', ['outage', 'schema', 'authentication'])
async def test_verified_outage_does_not_mask_a_concurrent_actionable_error(sibling):
    from job_bot.utils.http import WorkdayUnavailableError, workday_unavailability
    from test_workday_http_availability import URL, outage_response, http_client
    responses = [outage_response(), outage_response(status=401 if sibling == 'authentication' else 521)]
    http = http_client(responses, retries=0)
    completed = asyncio.Barrier(2)

    async def fetch(index):
        try:
            if index == 1 and sibling == 'schema':
                raise ValueError('Invalid jobPostingInfo schema')
            return await http.request('GET', URL)
        finally:
            # Exercise two completed failures, regardless of TLS worker timing.
            await completed.wait()

    with pytest.raises(Exception) as caught:
        async for batch in detail_batches([0, 1], fetch, limit=2):
            raise AssertionError('Expected failed batch')
    failure = caught.value
    assert failure.alert_metrics['batch_failed'] == 2
    if sibling == 'outage':
        assert isinstance(failure, WorkdayUnavailableError)
        assert workday_unavailability(failure) is failure
    else:
        assert workday_unavailability(failure) is None
        assert ('Invalid jobPostingInfo schema' if sibling == 'schema' else 'HTTP 401') in str(failure)


@pytest.mark.asyncio
@pytest.mark.parametrize('kinds', [('html', 'json'), ('html', '401'), ('html', 'outage'), ('outage', 'html')])
async def test_html_deferral_preserves_actionable_siblings_and_its_own_streak(kinds):
    from job_bot.company_sources.public_json import PublicInventoryError, UnexpectedHtmlError
    from job_bot.utils.http import HttpResponseError
    from test_company_http_recovery import Response
    from test_public_json_source import Source
    from test_workday_http_availability import URL, outage_response, http_client
    completed = asyncio.Barrier(2)

    async def fetch(kind):
        reply = (outage_response() if kind == 'outage' else
                 Response('<html>private-token</html>' if kind == 'html' else '{private-token',
                          status=401 if kind == '401' else 200))
        source = Source(http_client([reply], retries=0))
        try:
            return await source.request_json('GET', URL, 'detail')
        finally:
            await completed.wait()

    with pytest.raises((PublicInventoryError, HttpResponseError)) as caught:
        async for batch in detail_batches(kinds, fetch, limit=2):
            raise AssertionError('Expected failed batch')
    assert caught.value.alert_metrics['batch_failed'] == 2
    assert isinstance(caught.value, UnexpectedHtmlError) is ('outage' in kinds)
    if '401' in kinds:
        assert caught.value.status == 401
    assert 'private-token' not in str(caught.value)
