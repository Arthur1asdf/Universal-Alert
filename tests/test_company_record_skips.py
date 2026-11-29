"""Every registered company keeps valid jobs when an API omits a job's title."""
from copy import deepcopy
import importlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY, create_company_source
from job_bot.utils.feed_normalization import clean_feed_text


SOURCES = (
    'tiktok', 'bytedance',
    "ea",
    'astrolab', 'plaid', 'brex', 'block', 'adyen', 'chime', 'affirm', 'mastercard',
    'jpmorgan', 'citi', 'intel', 'qualcomm', 'arm', 'chewy', 'epicgames', 'airbnb',
    'cloudflare', 'dell', 'fidelity', 'vanguard', 'wellsfargo', 'zoox', 'redhat',
    'mercury',
    'rivian',
    'proctergamble',
    'linkedin',
    'atlassian',
    'salesforce',
    'zipline',
    'vercel',
    'rippling',
    'whatnot',
    'drw',
    'snowflake',
    'akunacapital',
    'spotify',
    'ziprecruiter',
    'playstation',
    'baesystems',
    'humana',
    'discord',
    'reddit',
    'att',
    'universalparks', 'nbcuniversal', 'universalmusic',
    'disney',
    'tmobile',
    'verizon',
    'cursor',
    'palantir',
    'stripe',
    'skydio',
    'datadog',
    'boozallen',
    'coleengineering',
    'boeing',
    'rtx',
    'meta',
    'northropgrumman',
    'walmart',
    'optiver',
    'publix',
    'amazon',
    'morganstanley',
    'shopify',
    'deshaw', 'cisco',
    'visa', 'anduril',
    'abbott', 'adobe', 'amd', 'apple', 'f5', 'axiomspace', 'blueorigin', 'capitalone', 'coinbase',
    'docusign', 'doordash', 'dropbox', 'ebay', 'epic', 'google', 'hrt', 'ibm', 'janestreet', 'leidos',
    'lockheed', 'micron', 'microsoft', 'netflix', 'notion', 'nvidia', 'pinterest',
    'ramp', 'riot', 'robinhood', 'spacex', 'xai', 'twilio', 'uber', 'voloridge', 'waymo',
)


def fixture_client(key):
    if key in {'tiktok', 'bytedance'}:
        from test_supplier_company_sources import client, board, fixture
        return client(board(*fixture(key)), board())
    if key in {"microsoft", "northropgrumman"}:
        from test_pcs_api_company_sources import client
        return client(key)
    if key in {'brex', 'block', 'adyen', 'chime', 'affirm', 'epicgames', 'airbnb', 'cloudflare'}:
        module = importlib.import_module('test_added_greenhouse_sources')
        return module.client(module.board(module.job(key), module.job(
            key, 2, title='Hardware Engineer New Grad', content='New graduates welcome.')))
    if key in {'intel', 'chewy', 'fidelity', 'vanguard', 'wellsfargo', 'redhat'}:
        module = importlib.import_module('test_added_workday_sources')
        return module.client(key, [module.job(key), module.job(
            key, 2, title='Hardware Engineer New Grad', jobDescription='New graduates welcome.')])
    if key in {'citi', 'arm'}:
        module = importlib.import_module('test_added_talentbrew_sources')
        return module.client(key, [module.job(key), module.job(
            key, 2, title='Hardware Engineer New Grad', description='New graduates welcome.')])
    if key == 'plaid':
        module = importlib.import_module('test_plaid_company_source')
        return module.client(module.board(module.job(), module.job(
            2, title='Hardware Engineer New Grad', employmentType='FullTime',
            descriptionPlain='New graduates welcome.')))
    if key == 'linkedin':
        module = importlib.import_module('test_linkedin_company_source')
        return module.client([module.job(), module.job(42, title='Hardware Engineer New Grad')])
    if key in {'universalparks', 'nbcuniversal', 'universalmusic'}:
        module = importlib.import_module('test_universal_company_sources')
        return module.client(key, [module.synthetic(key),
                                  module.synthetic(key, 2, title='Hardware Engineer New Grad')])
    if key in {'adobe', 'capitalone', 'notion'}:
        module = importlib.import_module('test_added_company_sources')
        return getattr(module, {'adobe': 'adobe_client', 'capitalone': 'capital_client', 'notion': 'notion_client'}[key])()
    module = importlib.import_module(f'test_{key}_company_source')
    if key == 'dropbox':
        return module.client(module.board(module.job()))
    if key == 'twilio':
        return module.client([module.job()])
    if key in {'hrt', 'pinterest', 'ramp'}:
        return module.client(module.fixture())
    if key == 'lockheed':
        return module.client(module.page([module.job()]))
    if key == 'ibm':
        return module.FakeHttpClient([module._fixture('ibm_page_1.json')])
    if key == 'microsoft':
        return module.client()
    if key == 'nvidia':
        rows = module._fixture()['data']['positions']
        return module.FakeHttpClient([module._page(rows)])
    return module.client()


@pytest.fixture(autouse=True)
def no_pcs_inventory_pacing(monkeypatch):
    # These fixture-only schema matrices do not test timing.
    monkeypatch.setattr('job_bot.company_sources.pcs_api.PCSSearchSource.request_interval_seconds', 0)



class OmitTitle:
    """Mutate public job data after fixture transport, keeping counts/IDs intact."""
    def __init__(self, client, title, mode, *, detail_only=False):
        self.client, self.title, self.mode = client, title, mode
        self.detail_only = detail_only
        self.changed = 0

    def __getattr__(self, key):
        return getattr(self.client, key)

    def value(self):
        return {'null': None, 'blank': '', 'wrong_type': {'private': 'private-token'}}.get(self.mode)

    def mutate(self, value):
        value = deepcopy(value)
        if isinstance(value, dict):
            for key, item in list(value.items()):
                if key == 'title' and isinstance(item, dict) and item.get('rendered') == self.title:
                    self.changed += 1
                    if self.mode == 'missing':
                        del item['rendered']
                    else:
                        item['rendered'] = self.value()
                    continue
                if key == 'title' and item == [self.title]:
                    self.changed += 1
                    if self.mode == 'missing':
                        del value[key]
                    else:
                        value[key] = [self.value()]
                    continue
                if key in {'title', 'Title', 'name', 'jobTitle', 'postingTitle', 'externalName', 'position', 'displayName', 'Job_Posting_Title', 'text'} and isinstance(item, str) and clean_feed_text(item) == self.title:
                    self.changed += 1
                    if self.mode == 'missing':
                        del value[key]
                    else:
                        value[key] = self.value()
                else:
                    value[key] = self.mutate(item)
        elif isinstance(value, list):
            if len(value) >= 20 and isinstance(value[1], str) and clean_feed_text(value[1]) == self.title:
                self.changed += 1
                value[1] = self.value()
            else:
                value = [self.mutate(item) for item in value]
        elif isinstance(value, str) and value.startswith('['):
            # Google's RPC frame contains its job arrays as nested JSON text.
            try:
                value = json.dumps(self.mutate(json.loads(value)))
            except ValueError:
                pass
        return value

    def body(self, text):
        # React Router's data endpoint uses the same reference table without HTML.
        if text.startswith('[{"_'):
            from test_shopify_company_source import _Hydration, html
            tree = _Hydration(text, data_api=True)
            data = self.mutate(tree.decode(0))
            route = next(iter(data))
            return html(data[route]['data'], route, data_api=True)
        if 'application/ld+json' in text and 'window.__appData' not in text:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(text, 'html.parser')
            for script in soup.select('script[type="application/ld+json"]'):
                script.string = json.dumps(self.mutate(json.loads(script.get_text())))
            return str(soup)
        marker = 'window._uniformPreloadedComposition='
        if marker in text:
            start = text.index(marker) + len(marker)
            value, end = json.JSONDecoder().raw_decode(text[start:])
            return text[:start] + json.dumps(self.mutate(value)) + text[start+end:]
        if 'window.__appData = ' in text:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(text, 'html.parser')
            for script in soup.find_all('script'):
                raw = script.get_text()
                if raw.startswith('window.__appData = '):
                    value, _ = json.JSONDecoder().raw_decode(raw.split(' = ', 1)[1])
                    script.string = 'window.__appData = ' + json.dumps(self.mutate(value)) + ';'
                elif script.get('type') == 'application/ld+json':
                    script.string = json.dumps(self.mutate(json.loads(raw)))
            return str(soup)
        if 'phApp.ddo = ' in text:
            start = text.index('phApp.ddo = ') + len('phApp.ddo = ')
            value, end = json.JSONDecoder().raw_decode(text[start:])
            return text[:start] + json.dumps(self.mutate(value)) + text[start+end:]
        marker = 'window.__PRELOAD_STATE__ = '
        if marker in text:
            start = text.index(marker) + len(marker)
            value, end = json.JSONDecoder().raw_decode(text[start:])
            return text[:start] + json.dumps(self.mutate(value)) + text[start+end:]
        prefix = ")]}'\n" if text.startswith(")]}'\n") else ''
        try:
            return prefix + json.dumps(self.mutate(json.loads(text[len(prefix):])))
        except ValueError:
            if 'window.__reactRouterContext.streamController.enqueue(' in text:
                from test_shopify_company_source import _Hydration, html
                data = self.mutate(_Hydration(text).decode(0))['loaderData']
                route = next(iter(data))
                return html(data[route], route)
            # Next.js titles must be mutated by exact JSON field value, not by
            # substring ("Quantitative Analyst" also prefixes two intern titles).
            if '__NEXT_DATA__' in text:
                from bs4 import BeautifulSoup
                soup = BeautifulSoup(text, 'html.parser')
                script = soup.find('script', id='__NEXT_DATA__')
                if script is not None:
                    script.string = json.dumps(self.mutate(json.loads(script.string)))
                    return str(soup)
            # Capital One/Epic expose titles in public HTML/JSON-LD hydration.
            if self.title in text:
                self.changed += 1
                return text.replace(self.title, '')
            return text

    async def get_json(self, *args, **kwargs):
        data, headers, status = await self.client.get_json(*args, **kwargs)
        if self.detail_only and not any(token in args[0] for token in ("/details/", "/jobDetails/", "/api/apply/v2/jobs/")):
            # Netflix details are an ID appended to the search URL.
            if not args[0].rsplit("/", 1)[-1].isdigit():
                return data, headers, status
        return self.mutate(data), headers, status

    async def post_json(self, *args, **kwargs):
        data, headers, status = await self.client.post_json(*args, **kwargs)
        if self.detail_only:
            return data, headers, status
        if isinstance(data, dict) and isinstance(data.get('results'), str):
            data = dict(data, results=self.body(data['results']))
        return self.mutate(data), headers, status

    async def get_text(self, *args, **kwargs):
        body, headers, status = await self.client.get_text(*args, **kwargs)
        if self.detail_only and args[0].rstrip("/").endswith("/jobs"):
            return body, headers, status
        return self.body(body), headers, status

    async def request(self, *args, **kwargs):
        response = await self.client.request(*args, **kwargs)
        owner = self
        params, body = kwargs.get('params', {}), kwargs.get('json', {})
        url = args[1]
        mutate = not self.detail_only or (
            '/job/' in url or '/FolderDetail/' in url or '/postings/' in url or url.endswith('/job') or '/direct-apply/' in url or '/opp/' in url or body.get('ddoKey') == 'jobDetail'
            or 'position_id' in params or 'ById;' in params.get('finder', '')
            or 'jobs.ashbyhq.com/whatnot/' in url
            or 'ats.rippling.com/rippling/jobs/' in url
            or 'www.deshaw.com/careers/' in url
            or 'www.shopify.com/careers/' in url
            or (url == 'https://www.amazon.jobs/en/search' and 'base_query' in params)
        )

        class Response:
            async def __aenter__(self):
                self.inner = await response.__aenter__()
                return self

            async def __aexit__(self, *args):
                return await response.__aexit__(*args)

            def __getattr__(self, name):
                return getattr(self.inner, name)

            async def text(self):
                text = await self.inner.text()
                return owner.body(text) if mutate else text

        return Response()


def test_skip_policy_covers_every_registered_company():
    assert set(SOURCES) == set(COMPANY_SOURCE_REGISTRY)


@pytest.mark.asyncio
@pytest.mark.parametrize('key', SOURCES)
@pytest.mark.parametrize('mode', ['missing', 'null', 'blank', 'wrong_type'])
async def test_incomplete_job_does_not_abort_other_jobs(key, mode, caplog, monkeypatch, morganstanley_verification_date):
    if key in {"northropgrumman", "meta", "rtx"}:
        monkeypatch.setattr(COMPANY_SOURCE_REGISTRY[key], "detail_interval_seconds", 0)
    if key == "rtx":
        monkeypatch.setattr(COMPANY_SOURCE_REGISTRY[key], "search_interval_seconds", 0)
    baseline = await create_company_source(key, fixture_client(key)).fetch()
    assert baseline.observations, key
    title = baseline.observations[0].title
    http = OmitTitle(fixture_client(key), title, mode)
    result = await create_company_source(key, http).fetch()
    assert http.changed > 0, key
    expected = {o.external_id for o in baseline.observations if o.title != title}
    assert {o.external_id for o in result.observations} == expected
    assert result.rejected >= baseline.rejected + len(baseline.observations) - len(expected)
    assert all(record.levelno < 40 for record in caplog.records)
    assert 'private-token' not in caplog.text


@pytest.mark.asyncio
async def test_blueorigin_sparse_rows_keep_later_pages_and_corrected_job_is_rechecked():
    module = importlib.import_module('test_blueorigin_company_source')
    jobs = [module.clone(i) for i in range(1, 23)]

    def sparse(method, url, kwargs, data):
        if method == 'POST':
            offset = kwargs['json']['offset']
            data = {'total': len(jobs) if offset == 0 else 0, 'facets': [],
                    'jobPostings': [module.row(job) for job in jobs[offset:offset+20]]}
        if method == 'POST' and kwargs['json']['offset'] == 0:
            data['jobPostings'][0] = {'bulletFields': ['R1']}
            data['jobPostings'][2] = {'bulletFields': ['R3']}
        return data

    source = create_company_source('blueorigin', module.client(jobs, mutate=sparse))
    source.queries = ('graduate',)
    result = await source.fetch()
    assert len(result.observations) == 20 and result.rejected == 2
    assert {o.raw_data['jobReqId'] for o in result.observations} == {f'R{i}' for i in range(1, 23)} - {'R1', 'R3'}
    assert any(call.kwargs.get('json', {}).get('offset') == 20 for call in source.http_client.request.await_args_list)
    source.http_client = module.client(jobs)
    source.queries = ('',)
    corrected = await source.fetch()
    assert len(corrected.observations) == 22 and corrected.rejected == 0


@pytest.mark.asyncio
async def test_skipped_job_reaches_runner_as_success_without_operator_ping(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.scrape_status import ScrapeStatusReporter

    module = importlib.import_module('test_blueorigin_company_source')
    jobs = [module.clone(1), module.clone(2, title='Software Engineer Internship')]
    config = config_factory()
    config.discord_log_channel_id = 123
    config.discord_alert_user_id = 456
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    http = OmitTitle(module.client(jobs), jobs[0]['title'], 'missing')
    sent = []

    async def send(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(id=len(sent))

    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(),
        thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    try:
        result = await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('blueorigin', http)
        assert result.observations == 1
        state = await database.get_feed_state('company_api_blueorigin')
        assert state['baseline_complete'] and not state['last_error']
        assert (await database.get_latest_source_run('company_api_blueorigin'))['status'] == 'success'
        await reporter.report(feed_group='company_sources', elapsed_seconds=1, stats=result)
        assert sent
        assert all(not message.get('content') and message['allowed_mentions'].users is False for message in sent)
        assert all('file' not in message for message in sent)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['linkedin', 'walmart', 'amazon', 'abbott', 'adobe', 'apple', 'f5', 'axiomspace', 'blueorigin',
                                'capitalone', 'ebay', 'epic', 'leidos', 'micron',
                                'netflix', 'twilio', 'uber'])
@pytest.mark.parametrize('mode', ['missing', 'null', 'blank', 'wrong_type'])
async def test_incomplete_detail_skips_only_that_job(key, mode, caplog):
    baseline = await create_company_source(key, fixture_client(key)).fetch()
    title = baseline.observations[0].title
    http = OmitTitle(fixture_client(key), title, mode, detail_only=True)
    result = await create_company_source(key, http).fetch()
    assert http.changed > 0
    assert {o.external_id for o in result.observations} == {
        o.external_id for o in baseline.observations if o.title != title
    }
    assert result.rejected > baseline.rejected
    assert all(record.levelno < 40 for record in caplog.records)
    assert 'private-token' not in caplog.text


@pytest.mark.asyncio
async def test_all_incomplete_first_page_does_not_hide_later_jobs():
    module = importlib.import_module('test_blueorigin_company_source')
    jobs = [module.clone(i) for i in range(1, 22)]

    def missing(method, url, kwargs, data):
        if method == 'POST' and kwargs['json']['offset'] == 0:
            data['jobPostings'] = [None for _ in data['jobPostings']]
        return data

    result = await create_company_source('blueorigin', module.client(jobs, mutate=missing)).fetch()
    assert len(result.observations) == 1 and result.rejected == 40
    assert result.observations[0].raw_data['jobReqId'] == 'R21'
