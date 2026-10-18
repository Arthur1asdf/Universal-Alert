"""Provider counters never change which actual job records a source accepts."""
from copy import deepcopy
import json
import re

import pytest

from job_bot.company_sources.registry import create_company_source
from test_company_record_skips import OmitTitle, fixture_client


SOURCES = (
    'abbott', 'adobe', 'amd', 'amazon', 'anduril', 'apple', 'axiomspace', 'blueorigin',
    'capitalone', 'cisco', 'coinbase', 'docusign', 'doordash', 'dropbox', 'ebay',
    'f5', 'google', 'hrt', 'ibm', 'leidos', 'lockheed', 'micron', 'microsoft', 'morganstanley',
    'netflix', 'nvidia', 'optiver', 'pinterest', 'publix', 'riot', 'robinhood',
    'spacex', 'twilio', 'uber', 'visa', 'voloridge', 'walmart', 'waymo', 'xai',
)
TOTAL_KEYS = {'total', 'totalCount', 'totalRecords', 'totalHits', 'TotalJobsCount',
              'totalResults', 'found', 'count', 'hits'}


class AdvisoryTotals(OmitTitle):
    def __init__(self, http, mode):
        super().__init__(http, '', mode)

    def value(self):
        if self.mode == 'wrong_type':
            return {'private': 'private-token'}
        if self.mode == 'drift':
            return 999999 if self.changed % 2 else 0
        return None

    def mutate(self, value):
        value = deepcopy(value)
        if isinstance(value, dict):
            for key, item in list(value.items()):
                # Elasticsearch's hits.hits is content, while numeric hits is metadata.
                if key in TOTAL_KEYS and not (key == 'hits' and isinstance(item, (dict, list))):
                    self.changed += 1
                    if self.mode == 'missing':
                        del value[key]
                    else:
                        value[key] = self.value()
                else:
                    value[key] = self.mutate(item)
        elif isinstance(value, list):
            if len(value) == 4 and isinstance(value[0], (list, type(None))) and value[3] == 20:
                # Google positional RPC envelope: preserve jobs and page size.
                self.changed += 1
                value[2] = self.value()
            else:
                value = [self.mutate(item) for item in value]
        elif isinstance(value, str) and value.startswith('['):
            try:
                value = json.dumps(self.mutate(json.loads(value)))
            except ValueError:
                pass
        return value

    def body(self, text):
        if 'data-total-job-results=' in text:
            # TalentBrew HTML counters are equally advisory.
            self.changed += 1
            return re.sub(r'data-total-(?:job-results|pages)=["\'][^"\']*["\']', '', text)
        return super().body(text)

    async def request(self, *args, **kwargs):
        response = await super().request(*args, **kwargs)
        owner = self

        class Headers:
            async def __aenter__(self):
                self.inner = await response.__aenter__()
                return self

            async def __aexit__(self, *args):
                return await response.__aexit__(*args)

            def __getattr__(self, key):
                value = getattr(self.inner, key)
                if key == 'headers':
                    value = dict(value)
                    for header in ('X-WP-Total', 'X-WP-TotalPages'):
                        if header in value:
                            owner.changed += 1
                            if owner.mode == 'missing':
                                del value[header]
                            else:
                                value[header] = str(owner.value())
                return value
        return Headers()


@pytest.mark.asyncio
@pytest.mark.parametrize('key', SOURCES)
@pytest.mark.parametrize('mode', ['missing', 'wrong_type', 'drift'])
async def test_actual_jobs_are_independent_of_reported_totals(key, mode):
    expected = await create_company_source(key, fixture_client(key)).fetch()
    http = AdvisoryTotals(fixture_client(key), mode)
    result = await create_company_source(key, http).fetch()
    assert http.changed > 0, key
    assert result.observations == expected.observations
    assert result.rejected == expected.rejected
    assert result.pages_checked == expected.pages_checked
    assert result.content_sha == expected.content_sha


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['missing', 'wrong_type', 'drift'])
async def test_unregistered_northrop_totals_are_advisory(mode):
    from test_northropgrumman_company_source import client
    from job_bot.company_sources.companies.northropgrumman import NorthropGrummanSource
    expected = await NorthropGrummanSource(client()).fetch()
    http = AdvisoryTotals(client(), mode)
    result = await NorthropGrummanSource(http).fetch()
    assert http.changed > 0
    assert result == expected


class WorkdayRewind(OmitTitle):
    """Live Workday behavior: an out-of-range offset returns page one again."""
    def __init__(self, http, changed_boundary=False):
        super().__init__(http, '', 'missing')
        self.first = {}
        self.boundaries = {}
        self.changed_boundary = changed_boundary

    async def request(self, method, url, **kwargs):
        payload = kwargs.get('json', {})
        self.query = (url, json.dumps({k: v for k, v in payload.items() if k != 'offset'}, sort_keys=True))
        return await super().request(method, url, **kwargs)

    def mutate(self, data):
        if not isinstance(data, dict) or 'jobPostings' not in data:
            return data
        data = deepcopy(data)
        # Missing totals must neither prevent detecting nor confirm this boundary.
        data.pop('total', None)
        rows = data['jobPostings']
        if rows:
            self.first.setdefault(self.query, rows)
        elif self.query in self.first:
            self.boundaries[self.query] = self.boundaries.get(self.query, 0) + 1
            data['jobPostings'] = deepcopy(self.first[self.query])
            if self.changed_boundary and self.boundaries[self.query] == 2:
                data['jobPostings'][0]['title'] = 'Changed boundary record'
        return data


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['f5', 'axiomspace', 'blueorigin', 'visa', 'walmart', 'leidos'])
async def test_workday_first_page_rewind_terminates_without_totals(key):
    expected = await create_company_source(key, fixture_client(key)).fetch()
    http = WorkdayRewind(fixture_client(key))
    result = await create_company_source(key, http).fetch()
    assert result.observations == expected.observations
    assert result.rejected == expected.rejected
    assert result.content_sha == expected.content_sha
    assert http.boundaries and all(n == 2 for n in http.boundaries.values())
    assert result.pages_checked > expected.pages_checked


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['f5', 'axiomspace', 'blueorigin', 'visa', 'walmart', 'leidos'])
async def test_workday_changed_rewind_fails_before_ingestion_with_operator_evidence(key, config_factory):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from test_riot_company_source import operator_output
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        with pytest.raises(ValueError, match='boundary') as error:
            await runner.run(key, WorkdayRewind(fixture_client(key), changed_boundary=True))
        pipeline.ingest_observations.assert_not_awaited()
        sent = await operator_output(config, error.value)
        for text in ('company_api_' + key, 'Expected:', 'Received:', 'Impact:', 'Next:', 'offset=', 'body_chars'):
            assert text in sent['attachment']
        assert 'private-token' not in json.dumps(sent)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['adobe', 'capitalone'])
async def test_actual_page_limit_has_operator_evidence(key, config_factory):
    from test_riot_company_source import operator_output
    source = create_company_source(key, fixture_client(key))
    source.max_pages = 0
    with pytest.raises(ValueError) as error:
        await source.fetch()
    sent = await operator_output(config_factory(), error.value)
    for text in ('company_api_' + key, 'Expected:', 'Received:', 'Impact:', 'Next:',
                 'page_limit', 'request_elapsed_seconds', 'source_elapsed_seconds', 'body_chars'):
        assert text in sent['attachment']
    assert 'private-token' not in json.dumps(sent)


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['anduril', 'coinbase', 'doordash', 'dropbox',
                                 'morganstanley', 'optiver', 'riot', 'spacex',
                                 'voloridge', 'waymo', 'xai'])
async def test_full_board_limits_measure_actual_rows_even_without_totals(key, config_factory):
    from test_riot_company_source import operator_output
    http = AdvisoryTotals(fixture_client(key), 'missing')
    source = create_company_source(key, http)
    source.max_jobs = 0
    with pytest.raises(ValueError) as error:
        await source.fetch()
    sent = await operator_output(config_factory(), error.value)
    for text in ('company_api_' + key, 'Expected:', 'Received:', 'Impact:', 'Next:'):
        assert text in sent['attachment']
    assert 'private-token' not in json.dumps(sent)
