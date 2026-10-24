from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from job_bot.company_sources.companies.microsoft import (
    MicrosoftResponseError,
    MicrosoftSource,
)
from job_bot.company_sources.registry import create_company_source

FIXTURES = Path("tests/fixtures/company_sources")


class FakeHttpClient:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def get_json(
        self, url: str, **kwargs: Any
    ) -> tuple[object, dict[str, str], int]:
        self.calls.append({"url": url, **kwargs})
        if not self.responses:
            return _fixture("microsoft_empty.json"), {}, 200
        return self.responses.pop(0), {}, 200


def _fixture(name: str) -> object:
    return json.loads((FIXTURES / name).read_text())


def test_microsoft_build_params_has_no_seniority_or_keyword_filter() -> None:
    params = MicrosoftSource.build_params(start=0)

    assert params["domain"] == "microsoft.com"
    assert params["location"] == "United States"
    assert "filter_seniority" not in params
    assert params["query"] == ""
    assert params["sort_by"] == "timestamp"
    assert params["start"] == "0"


@pytest.mark.asyncio
async def test_microsoft_fetch_adapts_intern_us_jobs() -> None:
    fixture = _fixture("microsoft_page_1.json")
    empty = _fixture("microsoft_empty.json")
    http = FakeHttpClient([fixture, empty])
    source = MicrosoftSource(http)  # type: ignore[arg-type]

    result = await source.fetch()

    assert result.source_id == "company_api_microsoft"
    assert result.pages_checked == 2
    assert result.content_sha
    assert len(http.calls) == 2
    assert all("filter_seniority" not in call["params"] for call in http.calls)
    assert len(result.observations) == 2
    assert result.observations[0].external_id == "1234567"
    assert result.observations[0].track == "internship"
    assert result.observations[0].application_url == (
        "https://apply.careers.microsoft.com/careers/job/1234567"
    )
    assert result.observations[0].locations == ["Redmond, WA, US"]
    assert result.observations[0].posted_date == "2026-08-15"
    assert result.observations[1].external_id == "7654321"
    assert result.observations[1].track == "new_grad"


@pytest.mark.asyncio
async def test_microsoft_fetch_accepts_empty_inventory() -> None:
    empty = _fixture("microsoft_empty.json")
    http = FakeHttpClient([empty, empty])
    source = MicrosoftSource(http)  # type: ignore[arg-type]

    result = await source.fetch()

    assert result.pages_checked == 1
    assert result.observations == []
    assert result.rejected == 0


@pytest.mark.asyncio
async def test_microsoft_fetch_ignores_malformed_count() -> None:
    source = MicrosoftSource(
        FakeHttpClient([_fixture("microsoft_malformed.json")])
    )  # type: ignore[arg-type]

    result = await source.fetch()
    assert result.observations == []


def test_microsoft_adapter_rejects_non_us_jobs() -> None:
    source = MicrosoftSource(FakeHttpClient([]))  # type: ignore[arg-type]
    position = {
        "id": "abc-123",
        "displayJobId": "9999999",
        "name": "Software Engineering Intern",
        "locations": ["London, United Kingdom"],
        "standardizedLocations": ["London, GB"],
        "postedTs": 1786795200,
        "positionUrl": "/careers/job/9999999",
    }
    assert source.to_observation(position) is None


def test_microsoft_adapter_rejects_missing_title() -> None:
    source = MicrosoftSource(FakeHttpClient([]))  # type: ignore[arg-type]
    position = {
        "id": "abc-123",
        "displayJobId": "9999999",
        "name": "",
        "locations": ["Redmond, Washington, United States"],
        "standardizedLocations": ["Redmond, WA, US"],
        "postedTs": 1786795200,
        "positionUrl": "/careers/job/9999999",
    }
    assert source.to_observation(position) is None


def test_microsoft_adapter_rejects_remote_without_us_evidence() -> None:
    source = MicrosoftSource(FakeHttpClient([]))  # type: ignore[arg-type]
    position = {
        "id": "abc-123",
        "displayJobId": "8888888",
        "name": "Software Engineering Intern",
        "locations": [],
        "standardizedLocations": [],
        "postedTs": 1786795200,
        "workLocationOption": "Remote",
        "positionUrl": "/careers/job/8888888",
    }
    obs = source.to_observation(position)
    assert obs is None
    position["locations"] = ["United States (Remote)"]
    assert source.to_observation(position).locations == ["United States (Remote)"]


def test_microsoft_posted_date_from_unix_timestamp() -> None:
    assert MicrosoftSource._posted_date(1786795200) == "2026-08-15"
    assert MicrosoftSource._posted_date(None) is None
    assert MicrosoftSource._posted_date("") is None


@pytest.mark.asyncio
async def test_microsoft_pagination() -> None:
    page1 = {
        "data": {
            "count": 25,
            "positions": [
                {
                    "id": f"id-{i}",
                    "displayJobId": str(1000 + i),
                    "name": f"Software Engineering Intern {i + 1000}",
                    "locations": ["Seattle, Washington, United States"],
                    "standardizedLocations": ["Seattle, WA, US"],
                    "postedTs": 1786795200,
                    "positionUrl": f"/careers/job/{1000 + i}",
                }
                for i in range(20)
            ],
        }
    }
    page2 = {
        "data": {
            "count": 25,
            "positions": [
                {
                    "id": f"id-{i}",
                    "displayJobId": str(1000 + i),
                    "name": f"Software Engineering Intern {i + 1000}",
                    "locations": ["Seattle, Washington, United States"],
                    "standardizedLocations": ["Seattle, WA, US"],
                    "postedTs": 1786795200,
                    "positionUrl": f"/careers/job/{1000 + i}",
                }
                for i in range(20, 25)
            ],
        }
    }
    empty = _fixture("microsoft_empty.json")
    http = FakeHttpClient([page1, page2, empty])
    source = MicrosoftSource(http)  # type: ignore[arg-type]

    result = await source.fetch()

    # Short pages and advisory counts do not stop collection before an empty page.
    assert result.pages_checked == 3
    assert len(result.observations) == 25
    assert http.calls[0]["params"]["start"] == "0"
    assert http.calls[1]["params"]["start"] == "20"


def test_company_source_registry_constructs_microsoft() -> None:
    http = FakeHttpClient([])
    source = create_company_source("microsoft", http)  # type: ignore[arg-type]
    assert isinstance(source, MicrosoftSource)


def job(**changes):
    return {**_fixture('microsoft_tulsa.json'), **changes}


def page(*rows):
    return {'status': 200, 'error': {'message': '', 'body': ''},
            'data': {'positions': list(rows), 'count': 999}}


@pytest.mark.asyncio
async def test_unfiltered_inventory_finds_tulsa_after_more_than_200_experienced_jobs():
    http = FakeHttpClient([
        page(*[job(id=i, displayJobId=str(i), name='Software Engineer II') for i in range(250)]),
        page(job()), page(),
    ])
    result = await MicrosoftSource(http).fetch()
    assert len(result.observations) == 1 and result.rejected == 250
    obs = result.observations[0]
    assert obs.external_id == '200063146' and obs.track == 'internship'
    assert obs.locations == ['Tulsa, OK, US'] and obs.posted_date == '2026-10-23'
    assert obs.application_url.endswith('/1970393557044771')
    assert [c['params']['start'] for c in http.calls] == ['0', '250', '251']
    assert all(c['params']['query'] == '' and 'filter_seniority' not in c['params'] for c in http.calls)


@pytest.mark.parametrize('title,track', [
    ('Software Engineering Intern', 'internship'), ('Hardware Engineering Co-op', 'internship'),
    ('Silicon Engineer Internship', 'internship'), ('Electrical Engineering Intern', 'internship'),
    ('Data Science: PhD Internship Opportunities - Redmond', 'internship'),
    ('Research Intern - Algorithms Group: Theory', 'internship'),
    ('Applied Science: Internship Opportunities - Redmond', 'internship'),
    ('Security Research Intern', 'internship'), ('Security Assurance Intern - CTJ - TS', 'internship'),
    ('Data Center Technicians INTERN', 'internship'), ('Product Management Intern', 'internship'),
    ('Technical Program Management Intern', 'internship'), ('UX Design Intern', 'internship'),
    ('Software Engineer - Recent Graduate', 'new_grad'), ('Hardware Engineer - New Grad', 'new_grad'),
    ('Data Scientist - Entry Level', 'new_grad'), ('Software Engineer - Early Career', 'new_grad'),
])
def test_local_supported_families_and_tracks(title, track):
    assert MicrosoftSource(None).to_observation(job(name=title)).track == track


@pytest.mark.parametrize('title', [
    'Software Engineer', 'Software Engineer II- CTJ- POLY', 'Senior Software Engineer Intern',
    'Principal Software Engineer - New Grad', 'Software Engineer II - New Graduate',
    'Software Engineering Manager Intern', 'Marketing Intern', 'Business Program Management INTERN',
    'Construction Project Management INTERN', 'International Sales', 'Software Engineer Intern / New Grad',
    'Security Research', 'Research Intern - Marketing',
])
def test_local_exclusions_ignore_provider_seniority(title):
    assert MicrosoftSource(None).to_observation(job(name=title, seniority='Intern')) is None


@pytest.mark.asyncio
async def test_matching_duplicate_is_quiet_and_pagination_continues():
    http = FakeHttpClient([page(job()), page(job()), page(job(id=42, displayJobId='42')), page()])
    result = await MicrosoftSource(http).fetch()
    assert len(result.observations) == 2 and result.pages_checked == 4
    assert result.rejected == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['schema', 'provider', 'row_limit', 'page_limit', 'conflict', 'decode'])
async def test_failure_reaches_operator_without_partial_ingestion_or_private_data(failure, config_factory):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.utils.http import HttpResponseError
    from test_riot_company_source import operator_output

    broken = {'data': {'positions': {'secret': 'private-token'}}}
    if failure == 'provider':
        broken = {'status': 500, 'error': {'message': 'private-token'}}
    if failure == 'conflict':
        broken = page(job(name='Hardware Engineering Intern'))
    http = FakeHttpClient([page(job()), broken])
    if failure in {'row_limit', 'page_limit'}:
        http = FakeHttpClient([page(job()), page(job(displayJobId='42'))])
    if failure == 'decode':
        error = HttpResponseError('GET', MicrosoftSource.api_url, phase='JSON decode', observed='JSONDecodeError',
            elapsed=0.1, attempts=1, timeout=20, status=200, content_type='text/html',
            body='<html>private-token</html>', next_step='No parser retry; next scheduled fetch.')
        http.get_json = AsyncMock(side_effect=[(page(job()), {}, 200), error])
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        with patch.object(MicrosoftSource, 'result_limit', 1 if failure == 'row_limit' else 5000), \
             patch.object(MicrosoftSource, 'max_pages', 1 if failure == 'page_limit' else 501):
            with pytest.raises((MicrosoftResponseError, HttpResponseError)) as caught:
                await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('microsoft', http)
        pipeline.ingest_observations.assert_not_awaited()
        sent = await operator_output(config, caught.value)
        for text in ('company_api_microsoft', 'Expected:', 'Impact:', 'Next:', 'start=',
                     'page_limit', 'row_limit', 'request_elapsed_seconds', 'source_elapsed_seconds', 'body_chars'):
            assert text in sent['attachment']
        assert 'private-token' not in json.dumps(sent)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('error_kind', ['timeout', 'rate_limit'])
async def test_transport_errors_preserve_status_phase_and_recovery(error_kind, config_factory):
    from unittest.mock import AsyncMock
    from job_bot.utils.http import HttpTimeoutError, RateLimitError
    from test_riot_company_source import operator_output
    if error_kind == 'timeout':
        from aiohttp import ClientTimeout
        error = HttpTimeoutError('GET', MicrosoftSource.api_url, phase='reading response body',
            elapsed=20, attempt_elapsed=20, timeout=ClientTimeout(total=20), attempts=1,
            status=200, content_type='application/json')
    else:
        error = RateLimitError(MicrosoftSource.api_url, 7200)
    http = FakeHttpClient([])
    http.get_json = AsyncMock(side_effect=error)
    with pytest.raises(type(error)) as caught:
        await MicrosoftSource(http).fetch()
    assert caught.value is error
    assert MicrosoftSource.defers_rate_limits
    sent = await operator_output(config_factory(), error)
    for text in ('company_api_microsoft', 'start=0', 'no partial', 'body_chars', 'Next:'):
        assert text in sent['attachment']
    if error_kind == 'timeout':
        assert 'reading response body' in sent['attachment']
        assert '200' in sent['attachment']
    else:
        assert 'returned 429' in str(error)
        assert 'cooldown' in sent['attachment']
