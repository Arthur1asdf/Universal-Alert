"""Unknown individual job records must not prevent other jobs from succeeding."""
from copy import deepcopy
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bs4 import BeautifulSoup

from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY, create_company_source
from job_bot.utils.feed_normalization import clean_feed_text
from test_company_record_skips import OmitTitle, SOURCES, fixture_client


@pytest.fixture(autouse=True)
def no_pcs_inventory_pacing(monkeypatch):
    # These fixture-only schema matrices do not test timing.
    monkeypatch.setattr('job_bot.company_sources.pcs_api.PCSSearchSource.request_interval_seconds', 0)



class ChangeJobField(OmitTitle):
    """Mutate one real fixture job, retaining HTTP envelopes and other records."""
    title_fields = {'title', 'Title', 'name', 'jobTitle', 'postingTitle', 'externalName', 'position', 'displayName', 'text', 'Job_Posting_Title'}

    def __init__(self, key, title, field, mode, *, detail_only=False):
        super().__init__(fixture_client(key), title, mode, detail_only=detail_only)
        self.key, self.field = key, field

    def value(self):
        return {'missing': None, 'null': None, 'blank': ' ', 'wrong_type': {'private': 'private-token'},
                'unknown': 'unknown-value'}[self.mode]

    def mutate(self, value):
        value = deepcopy(value)
        if isinstance(value, dict):
            matched = any((isinstance(item, str) and clean_feed_text(item) == self.title)
                          or item == [self.title]
                          or (isinstance(item, dict) and item.get('rendered') == self.title)
                          for key, item in value.items() if key in self.title_fields)
            if matched:
                if self.field is None:
                    self.changed += 1
                    return self.value()
                node = value
                for part in self.field[:-1]:
                    try:
                        node = node[part]
                    except (TypeError, KeyError, IndexError):
                        break
                else:
                    part = self.field[-1]
                    if ((isinstance(node, dict) and part in node)
                            or (isinstance(node, list) and type(part) is int and part < len(node))):
                        self.changed += 1
                        if self.mode == 'missing' and isinstance(node, dict):
                            node.pop(part)
                        else:
                            node[part] = self.value()
                return value
            return {key: self.mutate(item) for key, item in value.items()}
        if isinstance(value, list):
            # Google's job arrays are nested inside a JSON-encoded RPC string.
            if len(value) >= 20 and isinstance(value[1], str) and clean_feed_text(value[1]) == self.title:
                self.changed += 1
                if self.field is None:
                    return self.value()
                value[self.field[0]] = self.value()
                return value
            return [self.mutate(item) for item in value]
        if isinstance(value, str) and value.startswith('['):
            try:
                return json.dumps(self.mutate(json.loads(value)))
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
        marker = 'window._uniformPreloadedComposition='
        if marker in text:
            start = text.index(marker) + len(marker)
            value, end = json.JSONDecoder().raw_decode(text[start:])
            return text[:start] + json.dumps(self.mutate(value)) + text[start+end:]
        if 'window.__appData = ' in text:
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
            pass
        if 'window.__reactRouterContext.streamController.enqueue(' in text:
            from test_shopify_company_source import _Hydration, html
            data = self.mutate(_Hydration(text).decode(0))['loaderData']
            route = next(iter(data))
            return html(data[route], route)
        if 'self.__next_f.push' in text:
            def flight(match):
                decoded = json.loads(match[1])
                offset = decoded.index('{')
                return 'self.__next_f.push([1,' + json.dumps(decoded[:offset] + json.dumps(
                    self.mutate(json.loads(decoded[offset:])))) + '])'
            return re.sub(r'self\.__next_f\.push\(\[1,("(?:\\.|[^"\\])*")\]\)', flight, text)
        soup = BeautifulSoup(text, 'html.parser')
        changed = False
        for script in soup.find_all('script'):
            if script.get('id') == '__NEXT_DATA__' or script.get('type') == 'application/ld+json':
                script.string = json.dumps(self.mutate(json.loads(script.string)))
                changed = True
        if changed:
            return str(soup)
        if self.key == 'ea' and self.field is None:
            title = soup.select_one('.banner__text__title')
            main = soup.select_one('main')
            if title is not None and main is not None and title.get_text(' ', strip=True) == self.title:
                self.changed += 1
                main.decompose()
                return str(soup)
        # Epic's public microdata detail has no JSON record to mutate.
        if self.key == 'epic' and self.field is None:
            posting = soup.select_one('.jobDetail[itemtype="http://schema.org/JobPosting"]')
            if posting is not None and self.title in posting.get_text(' ', strip=True):
                self.changed += 1
                posting.decompose()
                return str(soup)
        return text

    async def request(self, *args, **kwargs):
        # Shopify, Meta and D. E. Shaw's HTML detail URLs have no shared /job/ prefix.
        detail_only = self.detail_only
        if detail_only and self.key == 'whatnot':
            self.detail_only = args[1] == COMPANY_SOURCE_REGISTRY[self.key].api_url
        elif detail_only and self.key in {'shopify', 'meta', 'deshaw'}:
            self.detail_only = args[1] == COMPANY_SOURCE_REGISTRY[self.key].source_url or args[1].endswith('.data') or '/_next/data/' in args[1] or args[1].endswith('/sitemap.xml')
        try:
            return await super().request(*args, **kwargs)
        finally:
            self.detail_only = detail_only


@pytest.mark.asyncio
@pytest.mark.parametrize('key', SOURCES)
@pytest.mark.parametrize('mode', ['null', 'wrong_type', 'unknown'])
async def test_unknown_job_record_preserves_other_jobs(key, mode, monkeypatch, caplog):
    if hasattr(COMPANY_SOURCE_REGISTRY[key], 'detail_interval_seconds'):
        monkeypatch.setattr(COMPANY_SOURCE_REGISTRY[key], 'detail_interval_seconds', 0)
    if key == "rtx":
        monkeypatch.setattr(COMPANY_SOURCE_REGISTRY[key], "search_interval_seconds", 0)
    baseline = await create_company_source(key, fixture_client(key)).fetch()
    title = baseline.observations[0].title
    http = ChangeJobField(key, title, None, mode)
    result = await create_company_source(key, http).fetch()
    assert http.changed > 0
    assert {o.external_id for o in result.observations} == {
        o.external_id for o in baseline.observations if o.title != title}
    assert result.rejected > baseline.rejected
    assert all(record.levelno < 40 for record in caplog.records)
    assert 'private-token' not in caplog.text


REGRESSIONS = [
    *[('rivian', field) for field in [('slug',), ('req_id',), ('description',), ('responsibilities',),
        ('qualifications',), ('posted_date',), ('country_code',), ('employment_type',),
        ('meta_data', 'client_code'), ('meta_data', 'icims', 'jps_is_public'), ('categories', 0, 'name')]],
    *[('linkedin', field) for field in [('location', 'country'), ('location', 'region'),
        ('experienceLevel', 'id'), ('company', 'identifier'), ('releasedDate',), ('defaultJobAd',), ('visibility',)]],
    *[('salesforce', (key,)) for key in ('Job_Requisition_Ref_ID', 'Employee_Type', 'Countries', 'External_Job_Posting_Site', 'External_Job_Posting_Start_Date', 'Job_Requisition_Primary_Location', 'Job_Requisition_Additional_Locations', 'Job_Description')],
    *[('salesforce', ('Countries', 0))],
    *[('atlassian', (key,)) for key in ('occupationalCategory', 'url', 'datePosted', 'validThrough')],
    ('atlassian', ('jobLocation', 0, 'address', 'addressCountry')),
    ('atlassian', ('jobLocation', 0, 'address', 'addressLocality')),
    *[('rippling', (key,)) for key in ('locations', 'employmentType', 'description', 'unlistedFromSearch', 'createdOn', 'activeJobApplication')],
    *[('whatnot', (key,)) for key in ('employmentType', 'secondaryLocations', 'locationName')],
    *[('snowflake', (key,)) for key in ('employmentType', 'isListed', 'applyUrl', 'publishedAt', 'secondaryLocations')],
    ('snowflake', ('address', 'postalAddress', 'addressCountry')),
    *[('baesystems', (key,)) for key in ('jobId', 'reqId', 'country', 'location',
        'description', 'requiredSkillsEducation', 'careerLevel', 'displayCareerSite',
        'jobVisibility', 'siteType', 'visibilityType', 'applyUrl', 'multi_location')],
    ('baesystems', ('multi_location', 0, 'country')),
    ('baesystems', ('multi_location', 0, 'location')),
    *[('proctergamble', (key,)) for key in ('jobId', 'reqId', 'country', 'location', 'postedDate',
        'applyUrl', 'experienceLevel', 'siteType', 'visibilityType', 'jobVisibility', 'description',
        'displayCareerSite', 'postingStatus', 'multi_location')],
    ('proctergamble', ('multi_location', 0, 'country')), ('proctergamble', ('multi_location', 0, 'location')),
    *[('humana', (key,)) for key in ('jobId', 'reqId', 'country', 'location', 'postedDate',
        'description', 'displayCareerSite', 'jobVisibility', 'siteType', 'visibilityType',
        'applyUrl', 'multi_location', 'postingStatus', 'jobStatus')],
    ('humana', ('multi_location', 0, 'country')), ('humana', ('multi_location', 0, 'location')),
    ('zipline', ('location', 'name')), ('zipline', ('application_deadline',)),
    ('zipline', ('first_published',)), ('zipline', ('metadata',)),
    ('ziprecruiter', ('location', 'name')), ('ziprecruiter', ('application_deadline',)),
    ('ziprecruiter', ('first_published',)),
    ('drw', ('location', 'name')), ('drw', ('offices', 0, 'name')),
    ('drw', ('offices', 0, 'location')), ('drw', ('application_deadline',)),
    ('drw', ('first_published',)),
    ('playstation', ('location', 'name')), ('playstation', ('application_deadline',)),
    ('playstation', ('first_published',)),
    *[('akunacapital', field) for field in [('location','name'), ('metadata',0,'value'),
        ('metadata',1,'value'), ('offices',0,'location'), ('first_published',), ('application_deadline',)]],
    ('mercury', ('location', 'name')), ('mercury', ('application_deadline',)),
    ('mercury', ('first_published',)), ('mercury', ('offices',)),
    ('vercel', ('location', 'name')), ('vercel', ('offices',)),
    ('vercel', ('offices', 0, 'location')), ('vercel', ('application_deadline',)),
    ('reddit', ('location', 'name')), ('reddit', ('application_deadline',)),
    ('att', ('identifier', 'value')), ('att', ('jobLocation', 0, 'address')),
    ('att', ('hiringOrganization', 'name')),
    *[('disney', (key,)) for key in ('jobId', 'reqId', 'country', 'location', 'postedDate',
        'description', 'displayCareerSite', 'jobVisibility', 'siteType', 'visibilityType',
        'applyUrl', 'multi_location', '_managementLevelExternalLabel', '_workerSubTypeLabel')],
    ('disney', ('multi_location', 0, 'country')), ('disney', ('multi_location', 0, 'location')),
    ('palantir', ('country',)), ('palantir', ('createdAt',)),
    ('palantir', ('lists', 0, 'content')), ('palantir', ('categories', 'allLocations')),
    ('discord', ('offices', 0, 'name')), ('discord', ('offices', 0, 'location')),
    ('discord', ('application_deadline',)), ('discord', ('first_published',)),
    ('stripe', ('offices', 0, 'name')), ('stripe', ('offices', 0, 'location')),
    ('stripe', ('application_deadline',)), ('stripe', ('first_published',)),
    ('datadog', ('metadata', 0, 'value')), ('datadog', ('location', 'name')),
    ('datadog', ('application_deadline',)), ('datadog', ('metadata', 0, 'name')),
    *[('verizon', (key,)) for key in ('jobPostingId', 'jobReqId', 'location', 'locationsText', 'externalPath', 'externalUrl', 'startDate', 'posted', 'canApply')],
    ('verizon', ('country', 'id')), ('verizon', ('jobRequisitionLocation', 'country', 'alpha2Code')),
    *[('boozallen', (key,)) for key in ('jobPostingId', 'jobReqId', 'location', 'locationsText',
      'externalPath', 'country', 'jobRequisitionLocation', 'canApply', 'posted', 'additionalLocations', 'startDate')],
    ('boozallen', ('country', 'id')), ('boozallen', ('jobRequisitionLocation', 'country', 'alpha2Code')),
    ('coleengineering', ('jobLocation',)), ('coleengineering', ('jobLocation', 0, 'address')),
    ('coleengineering', ('employmentType',)), ('coleengineering', ('datePosted',)),
    ('skydio', ('address', 'postalAddress', 'addressCountry')),
    ('skydio', ('employmentType',)), ('skydio', ('applyUrl',)),
    ('boeing', ('identifier', 'value')), ('boeing', ('jobLocation', 0, 'address')),
    ('boeing', ('hiringOrganization', 'name')),

    ('rtx', ('country', 'id')), ('rtx', ('country', 'descriptor')),
    ('rtx', ('jobRequisitionLocation', 'country', 'alpha2Code')),
    ('rtx', ('additionalLocations',)), ('rtx', ('canApply',)),
    ('adobe', ('experienceLevel',)), ('notion', ('employmentType',)), ('notion', ('jobUrl',)),
    ('apple', ('locations', 0, 'id')), ('apple', ('locations', 0, 'postLocationId')),
    ('doordash', ('metadata', 0, 'name')), ('waymo', ('metadata', 0, 'name')),
    ('amazon', ('id_icims',)), ('ebay', ('deadline',)),
    ('walmart', ('jobPostingId',)), ('walmart', ('location',)), ('walmart', ('locationsText',)),
    ('f5', ('jobPostingId',)), ('f5', ('location',)), ('f5', ('locationsText',)),
    ('visa', ('jobPostingId',)), ('visa', ('jobReqId',)),
    ('meta', ('directApply',)), ('meta', ('hiringOrganization',)),
    ('meta', ('hiringOrganization', 'name')), ('meta', ('jobLocation',)),
    ('meta', ('jobLocation', 0)), ('meta', ('jobLocation', 0, 'name')),
    ('meta', ('responsibilities',)), ('meta', ('validThrough',)),
]


@pytest.mark.asyncio
@pytest.mark.parametrize('key,field', REGRESSIONS)
@pytest.mark.parametrize('mode', ['missing', 'null', 'blank', 'wrong_type', 'unknown'])
async def test_unusable_fields_do_not_fail_the_source(key, field, mode, monkeypatch, caplog):
    if hasattr(COMPANY_SOURCE_REGISTRY[key], 'detail_interval_seconds'):
        monkeypatch.setattr(COMPANY_SOURCE_REGISTRY[key], 'detail_interval_seconds', 0)
    if key == "rtx":
        monkeypatch.setattr(COMPANY_SOURCE_REGISTRY[key], "search_interval_seconds", 0)
    baseline = await create_company_source(key, fixture_client(key)).fetch()
    title = baseline.observations[0].title
    http = ChangeJobField(key, title, field, mode)
    result = await create_company_source(key, http).fetch()
    assert http.changed > 0
    # Optional metadata may be absent; regardless, unrelated jobs must survive.
    assert {o.external_id for o in baseline.observations if o.title != title} <= {
        o.external_id for o in result.observations}
    assert all(record.levelno < 40 for record in caplog.records)
    assert 'private-token' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('key', SOURCES)
async def test_unknown_job_is_reported_as_success_without_operator_ping(key, config_factory, monkeypatch):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.scrape_status import ScrapeStatusReporter

    if hasattr(COMPANY_SOURCE_REGISTRY[key], 'detail_interval_seconds'):
        monkeypatch.setattr(COMPANY_SOURCE_REGISTRY[key], 'detail_interval_seconds', 0)
    if key == "rtx":
        monkeypatch.setattr(COMPANY_SOURCE_REGISTRY[key], "search_interval_seconds", 0)
    baseline = await create_company_source(key, fixture_client(key)).fetch()
    title = baseline.observations[0].title
    http = ChangeJobField(key, title, None, 'wrong_type')
    config = config_factory()
    config.discord_log_channel_id = 123
    config.discord_alert_user_id = 456
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    sent = []

    async def send(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(id=len(sent))

    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(), thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    try:
        result = await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(key, http)
        assert http.changed > 0
        assert result.observations == sum(o.title != title for o in baseline.observations)
        assert result.rejected > baseline.rejected
        source_id = COMPANY_SOURCE_REGISTRY[key].source_id
        state = await database.get_feed_state(source_id)
        assert state['baseline_complete'] and not state['last_error']
        assert (await database.get_latest_source_run(source_id))['status'] == 'success'
        await reporter.report(feed_group='company_sources', elapsed_seconds=1, stats=result)
        assert sent and all(not message.get('content') and 'file' not in message
                            and message['allowed_mentions'].users is False for message in sent)
    finally:
        await database.close()


DETAIL_SOURCES = ('proctergamble', 'linkedin', 'atlassian', 'whatnot', 'baesystems', 'att', 'disney', 'tmobile', 'verizon', 'boozallen', 'coleengineering', 'boeing', 'rtx', 'walmart', 'f5', 'axiomspace', 'blueorigin', 'visa', 'leidos', 'amazon',
                  'adobe', 'capitalone', 'apple', 'ebay', 'epic', 'cisco', 'deshaw',
                  'shopify', 'meta', 'northropgrumman', 'micron', 'twilio', 'uber', 'netflix', 'abbott')


@pytest.mark.asyncio
@pytest.mark.parametrize('key', DETAIL_SOURCES)
@pytest.mark.parametrize('mode', ['null', 'wrong_type', 'unknown'])
async def test_unusable_detail_job_preserves_other_jobs(key, mode, monkeypatch, caplog):
    if hasattr(COMPANY_SOURCE_REGISTRY[key], 'detail_interval_seconds'):
        monkeypatch.setattr(COMPANY_SOURCE_REGISTRY[key], 'detail_interval_seconds', 0)
    if key == "rtx":
        monkeypatch.setattr(COMPANY_SOURCE_REGISTRY[key], "search_interval_seconds", 0)
    baseline = await create_company_source(key, fixture_client(key)).fetch()
    title = baseline.observations[0].title
    http = ChangeJobField(key, title, None, mode, detail_only=True)
    result = await create_company_source(key, http).fetch()
    assert http.changed > 0
    assert {o.external_id for o in result.observations} == {
        o.external_id for o in baseline.observations if o.title != title}
    assert result.rejected > baseline.rejected
    assert all(record.levelno < 40 for record in caplog.records)
    assert 'private-token' not in caplog.text
