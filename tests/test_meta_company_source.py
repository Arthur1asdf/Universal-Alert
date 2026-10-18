"""Sanitized public Meta JSON-LD; mutations below are synthetic regression cases."""
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import aiohttp
import pytest

from job_bot.company_sources.companies.meta import DETAIL_ROOT, SITEMAP, MetaResponseError, MetaSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpTimeoutError, RateLimitError


INTERN = '1952991802037374'
GRAD = '1084023187741651'
MISSING = '691715269835265'
CANARY = 'private-token-cookie-value'


def records():
    return json.loads(Path('tests/fixtures/company_sources/meta_jobs.json').read_text())


def job(job_id=INTERN, **changes):
    row = records()[job_id]
    row.update(changes)
    return row


def detail(job_id, row):
    return (f'<link rel="canonical" href="{DETAIL_ROOT}{job_id}/">'
            + (f'<script type="application/ld+json">{json.dumps(row)}</script>' if row is not None else ''))


def sitemap(ids):
    return ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + ''.join(f'<url><loc>{DETAIL_ROOT}{jid}/</loc><lastmod>2099-01-01</lastmod></url>' for jid in ids)
            + '</urlset>')


def client(rows=None, *, overrides=None, xml=None):
    rows = records() if rows is None else rows
    overrides = {} if overrides is None else overrides
    class Response:
        def __init__(self, body, status=200, mime='text/html', headers=None):
            self.status = status
            self.headers = {'Content-Type': mime, **(headers or {})}
            self.text = AsyncMock(return_value=body)
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
    async def request(method, url, **kwargs):
        override = overrides.get(url)
        if isinstance(override, BaseException): raise override
        if override is not None: return Response(*override)
        if url == SITEMAP: return Response(sitemap(rows) if xml is None else xml, mime='application/xml')
        jid = MetaSource.job_id(url)
        return Response(detail(jid, rows[jid]))
    return SimpleNamespace(request=AsyncMock(side_effect=request))


def observation(row, jid=INTERN):
    record, reason = MetaSource.read_detail(detail(jid, row), jid, {})
    assert reason is None
    return MetaSource.to_observation(record)


@pytest.fixture(autouse=True)
def fast_details(monkeypatch):
    monkeypatch.setattr(MetaSource, 'detail_interval_seconds', 0)


@pytest.mark.parametrize('changes', [
    {'title': 'Software Engineer'}, {'title': 'Senior Software Engineer Intern'},
    {'title': 'Marketing Intern'}, {'directApply': False},
    {'qualifications': 'This role is not intended for recent graduates.'},
    {'qualifications': 'This is not an internship.'},
    {'qualifications': 'Three years of professional experience required.'},
    {'datePosted': 'not a date'}, {'datePosted': '2026-10-01'},
    {'validThrough': '2020-01-01T00:00:00Z'}, {'validThrough': 'unknown'},
    {'jobLocation': [{'name': 'Remote', 'address': {'addressCountry': 'US'}}]},
    {'jobLocation': [{'name': 'Austin, TX', 'address': {'addressCountry': 'CA'}}]},
    {'jobLocation': [{'name': 'Toronto, Canada', 'address': {'addressCountry': 'US'}}]},
])
def test_ineligible_and_invalid_dates_never_become_deliveries(changes):
    assert observation(job(**changes)) is None


@pytest.mark.parametrize('required,track,blocked', [
    ('Currently pursuing a PhD.\n3 years of Python experience.', 'internship', False),
    ('Currently pursuing a PhD.\n3 years of industry research experience.', 'internship', True),
    ('Currently pursuing a PhD.\nOne year of full-time work experience.', 'internship', True),
    ('1 year of professional experience required.', 'new_grad', True),
    ('Two years of Python experience.', 'new_grad', True),
    ('0-2 years of professional experience.', 'new_grad', False),
    ('0 to 2 years of professional experience.', 'new_grad', False),
    ('No more than 2 years of experience.', 'new_grad', False),
    ('At most 2 years of experience. 1 year of industry experience required.', 'new_grad', True),
    ('2 years of academic research experience.', 'new_grad', False),
    ('3 years of experience preferred.', 'new_grad', False),
    ('PhD degree or 2 years of industry experience.', 'new_grad', False),
    ('2 years of experience or an advanced degree with equivalent experience.', 'new_grad', False),
    ('No experience required.\nPreferred Qualifications\n3 years of industry experience.', 'new_grad', False),
])
def test_professional_vs_academic_experience(required, track, blocked):
    assert MetaSource.requires_professional_experience(required, track) is blocked


def test_mixed_country_alternatives_preserve_only_verified_us():
    row = job(jobLocation=[{'name': 'Austin, TX', 'address': {'addressCountry': 'US'}},
                          {'name': 'Toronto, Canada', 'address': {'addressCountry': 'CA'}}])
    assert observation(row).locations == ['Austin, TX']
