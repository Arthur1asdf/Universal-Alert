import asyncio
import json
from pathlib import Path

import aiohttp
import pytest

from job_bot.feed_health import _format_duration
from job_bot.github_feeds import (
    FEEDS,
    JOBRIGHT_BLOCK_BACKOFF_STEPS,
    JOBRIGHT_MAX_EGRESS_ATTEMPTS,
    JOBRIGHT_POLL_INTERVAL_SECONDS,
    JOBRIGHT_PUBLIC_WINDOW_SIZE,
    JOBRIGHT_TAXONOMY_IDS,
    build_jobright_public_query,
    FeedDefinition,
    GitHubFeedFetcher,
    classify_jobright_failure,
    jobright_backoff_seconds,
    parse_intern_engine_json,
    parse_jobright_next_data,
    parse_jobright_public_cards,
    parse_markdown_table,
    parse_simplify_json,
)
from job_bot.utils.http import HttpResponseError, HttpTimeoutError, ProxyEndpoint, RateLimitError


FIXTURES = Path("tests/fixtures")


def _jobright_card(
    job_id: str,
    *,
    title: str = "Software Engineer Intern",
    seniority: str = "Intern",
    employment_type: str = "Internship",
    repost: bool = False,
    original_url: str | None = None,
) -> dict[str, object]:
    return {
        "companyResult": {"companyName": "Example Corp"},
        "jobResult": {
            "jobId": job_id,
            "jobTitle": title,
            "jobSeniority": seniority,
            "jobLocation": "Austin, TX",
            "jobLocations": ["Austin, TX"],
            "applyLink": f"https://jobright.ai/jobs/info/{job_id}",
            "originalUrl": original_url,
            "employmentType": employment_type,
            "internHireDate": "Summer 2027",
            "publishTime": "2026-08-14 13:39:51",
            "repost": repost,
        },
    }


def _jobright_html(query: dict[str, object], cards: list[dict[str, object]]) -> str:
    return (
        '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps({"props": {"pageProps": {"query": query, "jobList": cards}}})
        + "</script>"
    )


def test_simplify_parser_keeps_only_active_explicit_us_rows() -> None:
    definition = FeedDefinition(
        "simplify_test",
        "Simplify",
        "owner/repo",
        "dev",
        "listings.json",
        "internship",
        parse_simplify_json,
    )
    jobs, rejected = parse_simplify_json(
        (FIXTURES / "feed_simplify.json").read_text(encoding="utf-8"),
        definition,
    )

    assert len(jobs) == 1
    assert jobs[0].external_id == "us-1"
    assert jobs[0].cycle == "summer 2027"
    assert jobs[0].application_url == "https://jobs.example.com/roles/1?utm_source=github"
    assert rejected == 1


def test_simplify_new_grad_cycle_uses_structured_terms() -> None:
    definition = FeedDefinition(
        "simplify_new_grad_test",
        "Simplify",
        "owner/repo",
        "dev",
        "listings.json",
        "new_grad",
        parse_simplify_json,
        cycle_hint="2027",
    )
    payload = json.dumps(
        [
            {
                "company_name": "Example Corp",
                "id": "ng-1",
                "title": "Software Engineer - New Grad",
                "active": True,
                "terms": ["2026"],
                "url": "https://jobs.example.com/new-grad/1",
                "locations": ["Austin, TX"],
            }
        ]
    )

    jobs, rejected = parse_simplify_json(payload, definition)

    assert rejected == 0
    assert jobs[0].cycle == "2026"


def test_markdown_parser_handles_html_and_markdown_apply_links() -> None:
    definition = FeedDefinition(
        "speedy_test",
        "SpeedyApply",
        "owner/repo",
        "main",
        "README.md",
        "internship",
        parse_markdown_table,
        trusted_us=True,
    )
    jobs, rejected = parse_markdown_table(
        (FIXTURES / "feed_speedy.md").read_text(encoding="utf-8"),
        definition,
    )

    assert len(jobs) == 1
    assert jobs[0].company == "Example Corp"
    assert jobs[0].locations == ["Austin, TX"]
    assert jobs[0].application_url == "https://jobs.example.com/roles/1?ref=board"
    assert rejected == 1


@pytest.mark.parametrize(("source_date", "expected_date"), [
    ("Sep 14, 2026", "2026-09-14"),
    ("September 14, 2026", "2026-09-14"),
    ("Dec 31, 2025", "2025-12-31"),
    ("Jan 01, 2027", "2027-01-01"),
    ("Feb 29, 2028", "2028-02-29"),
    ("Feb 29, 2026", None),
    ("Sep 14", None),
    ("—", None),
    ("", None),
    ("2026-09-14", "2026-09-14"),
])
def test_intern_engine_readme_preserves_explicit_posting_dates(source_date, expected_date):
    definition = next(feed for feed in FEEDS if feed.source_id == "intern_engine_readme")
    markdown_text = f"""
| Company | Role | Category | Location | Skills | Posted | Apply |
|---|---|---|---|---|---|---|
| Example Corp ✓ | Software Engineer, Intern 🆕 | Software | Pittsburgh, PA | Python | {source_date} | [Apply](https://jobs.example.com/roles/one) [#2](https://jobs.example.com/roles/two) |
"""

    jobs, rejected = parse_markdown_table(markdown_text, definition)

    assert rejected == 0
    assert len(jobs) == 2
    assert all(job.posted_date == expected_date for job in jobs)
    assert all(job.raw_data["source_date"] == source_date for job in jobs)


def test_markdown_parser_keeps_only_us_parts_of_mixed_location_rows() -> None:
    definition = FeedDefinition(
        "readme_test",
        "README",
        "owner/repo",
        "main",
        "README.md",
        "internship",
        parse_markdown_table,
        cycle_hint="Summer 2027",
    )
    markdown_text = """
| Company | Role | Location | Terms | Application | Age |
| --- | --- | --- | --- | --- | --- |
| 🔥 Example Corp ✓ | Software Intern | Toronto, Canada<br>Austin, TX | Summer 2027 | [Simplify](https://simplify.jobs/p/one?utm_source=test) [Direct](https://jobs.example.com/roles/one?utm_source=test) | 0d |
| ↳ | Platform Intern | Remote in Canada<br>Remote in USA | Summer 2027 | [Apply #1](https://jobs.example.com/roles/two?gh_jid=2&utm_campaign=x) [Apply #2](https://jobs.example.com/roles/three?gh_jid=3) | 1d |
"""

    jobs, rejected = parse_markdown_table(markdown_text, definition)

    assert rejected == 0
    assert len(jobs) == 3
    assert [job.company for job in jobs] == ["Example Corp"] * 3
    assert jobs[0].locations == ["Austin, TX"]
    assert jobs[0].application_url == "https://jobs.example.com/roles/one?utm_source=test"
    assert jobs[1].locations == ["Remote in USA"]
    assert {job.application_url for job in jobs[1:]} == {
        "https://jobs.example.com/roles/two?gh_jid=2&utm_campaign=x",
        "https://jobs.example.com/roles/three?gh_jid=3",
    }


@pytest.mark.parametrize("apply_header", ["Apply", "Application", "Posting"])
@pytest.mark.parametrize("apply_before_location", [True, False])
def test_markdown_parser_finds_apply_links_by_header(
    apply_header: str, apply_before_location: bool,
) -> None:
    definition = next(feed for feed in FEEDS if feed.source_id == "intern_engine_readme")
    headers = ["Company", "Role", "Location", "Skills", "Posted"]
    rows = [
        ["[Example Corp ✓](https://example.com)", "Software Intern - Summer 2027 🆕",
         "Pittsburgh, PA", "[Python](https://www.python.org)", "Sep 15, 2026"],
        ["Canada Corp", "Software Intern", "Toronto, Canada", "Python", "Sep 15, 2026"],
        ["Closed Corp", "Software Intern 🔒", "Boston, MA", "Python", "Sep 14, 2026"],
        ["Missing Link Corp", "Software Intern", "Boston, MA",
         "[Python](https://www.python.org)", "Sep 15, 2026"],
    ]
    links = [
        '[Apply](https://jobs.example.com/roles/one) '
        '<a href="https://jobs.example.com/roles/two">#2</a>',
        "[Apply](https://jobs.example.com/roles/canada)",
        "[Apply](https://jobs.example.com/roles/closed)",
        "—",
    ]
    apply_index = 2 if apply_before_location else len(headers)
    headers.insert(apply_index, apply_header)
    for row, link in zip(rows, links):
        row.insert(apply_index, link)
    markdown_text = "\n".join(
        "| " + " | ".join(row) + " |"
        for row in [headers, ["---"] * len(headers), *rows]
    )

    jobs, rejected = parse_markdown_table(markdown_text, definition)

    assert rejected == 2
    assert [job.application_url for job in jobs] == [
        "https://jobs.example.com/roles/one",
        "https://jobs.example.com/roles/two",
    ]
    assert all(job.company == "Example Corp" for job in jobs)
    assert all(job.locations == ["Pittsburgh, PA"] for job in jobs)
    assert all(job.posted_date == "2026-09-15" for job in jobs)
    assert all(job.cycle == "summer 2027" for job in jobs)


def test_markdown_parser_handles_simplify_unlabelled_term_column() -> None:
    definition = next(feed for feed in FEEDS if feed.source_id == "simplify_offseason_internships")
    html = """
<table>
<tr><th>Company</th><th>Role</th><th>Location</th><th>Application</th><th>Age</th></tr>
<tr><td>Example Corp</td><td>Software Intern</td><td>Austin, TX</td><td>Winter 2026</td>
<td><a href="https://jobs.example.com/roles/one">Apply</a>
<a href="https://simplify.jobs/p/one">Simplify</a></td><td>0d</td></tr>
</table>
"""

    jobs, rejected = parse_markdown_table(html, definition)

    assert rejected == 0
    assert len(jobs) == 1
    assert jobs[0].application_url == "https://jobs.example.com/roles/one"
    assert jobs[0].cycle == "winter 2026"
    assert jobs[0].posted_date is not None
    assert jobs[0].raw_data["source_date"] == "0d"


def test_runtime_feeds_cover_only_us_job_surfaces() -> None:
    configured = {(feed.repository, feed.branch, feed.path) for feed in FEEDS}

    assert configured == {
        ("ApplyGuy/2027-Internships", "main", "data/internships.json"),
        ("ApplyGuy/2027-New-Grad-Jobs", "main", "data/new-grad-jobs.json"),
        ("SimplifyJobs/Summer2027-Internships", "dev", "README.md"),
        ("SimplifyJobs/Summer2027-Internships", "dev", "README-Off-Season.md"),
        ("SimplifyJobs/New-Grad-Positions", "dev", "README.md"),
        ("speedyapply/2027-SWE-College-Jobs", "main", "README.md"),
        ("speedyapply/2027-SWE-College-Jobs", "main", "NEW_GRAD_USA.md"),
        ("sndsh404/summer-2027-internships", "main", "README.md"),
        (
            "zshah101/Automated-List-Of-Summer-2027-and-Fall-2026-Tech-Internships",
            "main",
            "README.md",
        ),
        (
            "zshah101/Automated-List-Of-Summer-2027-and-Fall-2026-Tech-Internships",
            "main",
            "docs/api/jobs.json",
        ),
        ("jobright.ai", "public", "taxonomy-window/internship"),
        ("jobright.ai", "public", "taxonomy-window/new-grad"),
    }

    assert all("INTL" not in feed.path for feed in FEEDS)
    assert all(not feed.trusted_us for feed in FEEDS)
    assert {feed.provider for feed in FEEDS if feed.repository == "jobright.ai"} == {"jobright"}
    # Jobright runs every minute while repository feeds retain their five-minute cadence.
    assert {
        feed.poll_interval_seconds
        for feed in FEEDS
        if feed.repository == "jobright.ai"
    } == {60}
    assert all(
        feed.poll_interval_seconds == 300
        for feed in FEEDS
        if feed.repository != "jobright.ai"
    )


def test_jobright_parser_uses_public_us_listings_and_keeps_tracks_separate() -> None:
    internship_definition = FeedDefinition(
        "jobright_internships",
        "Jobright",
        "jobright.ai",
        "public",
        "software-engineer-intern-jobs-in-united-states",
        "internship",
        parse_jobright_next_data,
        fetch_url="https://jobright.ai/jobs/software-engineer-intern-jobs-in-united-states",
    )
    new_grad_definition = FeedDefinition(
        "jobright_new_grad",
        "Jobright",
        "jobright.ai",
        "public",
        "software-engineer-new-graduate-jobs-in-united-states",
        "new_grad",
        parse_jobright_next_data,
        fetch_url="https://jobright.ai/jobs/software-engineer-new-graduate-jobs-in-united-states",
    )
    payload = (FIXTURES / "feed_jobright.html").read_text(encoding="utf-8")

    internships, internship_rejected = parse_jobright_next_data(payload, internship_definition)
    new_grads, new_grad_rejected = parse_jobright_next_data(payload, new_grad_definition)

    assert internship_rejected == 2
    assert len(internships) == 1
    assert internships[0].external_id == "intern-us-1"
    assert internships[0].locations == ["Austin, TX"]
    assert internships[0].cycle == "fall 2026"
    assert internships[0].posted_date == "2026-08-14"
    assert internships[0].raw_data["jobright_publish_time"] == "2026-08-14 13:39:51"
    assert internships[0].application_url == "https://jobright.ai/jobs/info/intern-us-1?utm_source=example"

    assert new_grad_rejected == 2
    assert len(new_grads) == 1
    assert new_grads[0].external_id == "grad-us-1"
    assert new_grads[0].cycle == "2027"
    assert new_grads[0].locations == ["United States"]


def test_jobright_new_grad_parser_keeps_explicit_entry_level_and_engineer_one_roles() -> None:
    definition = FeedDefinition(
        "jobright_new_grad",
        "Jobright",
        "jobright.ai",
        "public",
        "software-engineer-new-graduate-jobs-in-united-states",
        "new_grad",
        parse_jobright_next_data,
        fetch_url="https://jobright.ai/jobs/software-engineer-new-graduate-jobs-in-united-states",
        provider="jobright",
    )
    cards = [
        _jobright_card(
            "entry-level-1",
            title="Entry Level Platform Engineer",
            seniority="Entry Level",
            employment_type="Full-time",
        ),
        _jobright_card(
            "engineer-one-1",
            title="Software Engineer 1 - Commerce Engineering",
            seniority="Entry Level",
            employment_type="Full-time",
        ),
    ]

    jobs, rejected = parse_jobright_public_cards(cards, definition)

    assert rejected == 0
    assert [job.external_id for job in jobs] == ["entry-level-1", "engineer-one-1"]


def test_jobright_repost_flag_does_not_override_url_deduplication() -> None:
    definition = FeedDefinition(
        "jobright_internships",
        "Jobright",
        "jobright.ai",
        "public",
        "software-engineer-intern-jobs-in-united-states",
        "internship",
        parse_jobright_next_data,
        fetch_url="https://jobright.ai/jobs/software-engineer-intern-jobs-in-united-states",
        provider="jobright",
    )
    jobs, rejected = parse_jobright_public_cards(
        [_jobright_card("fresh"), _jobright_card("reposted", repost=True)],
        definition,
    )

    assert [job.external_id for job in jobs] == ["fresh", "reposted"]
    assert rejected == 0


def test_jobright_parser_keeps_jobright_as_the_primary_application_url() -> None:
    definition = FeedDefinition(
        "jobright_internships",
        "Jobright",
        "jobright.ai",
        "public",
        "software-engineer-intern-jobs-in-united-states",
        "internship",
        parse_jobright_next_data,
        fetch_url="https://jobright.ai/jobs/software-engineer-intern-jobs-in-united-states",
        provider="jobright",
    )
    jobs, rejected = parse_jobright_public_cards(
        [
            _jobright_card(
                "direct-apply",
                original_url="https://jobs.example.com/roles/direct-apply?utm_source=jobright",
            ),
            _jobright_card("invalid-original", original_url="javascript:alert(1)"),
        ],
        definition,
    )

    assert rejected == 0
    assert jobs[0].application_url == "https://jobright.ai/jobs/info/direct-apply"
    assert jobs[1].application_url == "https://jobright.ai/jobs/info/invalid-original"


def _jobright_definition(track: str = "internship") -> FeedDefinition:
    source_id = "jobright_internships" if track == "internship" else "jobright_new_grad"
    path = (
        "software-engineer-intern-jobs-in-united-states"
        if track == "internship"
        else "software-engineer-new-graduate-jobs-in-united-states"
    )
    return FeedDefinition(
        source_id,
        "Jobright",
        "jobright.ai",
        "public",
        path,
        track,
        parse_jobright_next_data,
        fetch_url=f"https://jobright.ai/jobs/{path}",
        provider="jobright",
        poll_interval_seconds=JOBRIGHT_POLL_INTERVAL_SECONDS,
    )


@pytest.mark.asyncio
async def test_jobright_fetcher_requests_the_computer_science_taxonomy_window() -> None:
    definition = _jobright_definition()

    class FakeHttpClient:
        def __init__(self) -> None:
            self.requests: list[str] = []
            self.bodies: list[dict] = []
            self.listing_fetches = 0

        async def get_text(self, _url, *, headers):
            self.listing_fetches += 1
            return _jobright_html({}, [_jobright_card("listing-only")]), {}, 200

        async def post_json(self, url, *, json):
            self.requests.append(url)
            self.bodies.append(json)
            cards = [_jobright_card("intern-1"), _jobright_card("intern-2")]
            return {"success": True, "result": {"jobList": cards}}, {}, 200

    client = FakeHttpClient()
    result = await GitHubFeedFetcher(jobright_http_client=client).fetch(  # type: ignore[arg-type]
        definition,
        _UnusedHttpClient(),  # type: ignore[arg-type]
        etag='"old-page"',
        last_modified="Wed, 12 Aug 2026 12:00:00 GMT",
    )

    # The listing page is a fallback surface only; a healthy poll never fetches it.
    assert client.listing_fetches == 0
    assert len(client.requests) == 1
    assert f"count={JOBRIGHT_PUBLIC_WINDOW_SIZE}" in client.requests[0]
    assert "sortCondition=1" in client.requests[0]

    body = client.bodies[0]
    assert [entry["taxonomyId"] for entry in body["jobTaxonomyList"]] == list(
        JOBRIGHT_TAXONOMY_IDS
    )
    assert body["seniority"] == [1]
    assert [job.external_id for job in result.observations] == ["intern-1", "intern-2"]
    assert result.degraded_reason is None


@pytest.mark.asyncio
async def test_jobright_fetcher_shares_one_window_across_both_tracks() -> None:
    class CountingHttpClient:
        def __init__(self) -> None:
            self.post_count = 0

        async def get_text(self, _url, *, headers):
            raise AssertionError("the listing page must not be fetched on a healthy poll")

        async def post_json(self, _url, *, json):
            self.post_count += 1
            cards = [
                _jobright_card("intern-1"),
                _jobright_card(
                    "grad-1",
                    title="Software Engineer I - Platform",
                    seniority="Entry Level",
                    employment_type="Full-time",
                ),
            ]
            return {"success": True, "result": {"jobList": cards}}, {}, 200

    client = CountingHttpClient()
    fetcher = GitHubFeedFetcher(jobright_http_client=client)  # type: ignore[arg-type]
    internships, new_grads = await asyncio.gather(
        fetcher.fetch(_jobright_definition("internship"), _UnusedHttpClient()),  # type: ignore[arg-type]
        fetcher.fetch(_jobright_definition("new_grad"), _UnusedHttpClient()),  # type: ignore[arg-type]
    )

    assert client.post_count == 1
    assert [job.external_id for job in internships.observations] == ["intern-1"]
    assert [job.external_id for job in new_grads.observations] == ["grad-1"]


@pytest.mark.asyncio
async def test_jobright_public_page_limit_serves_both_tracks_without_fallback():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from urllib.parse import parse_qs, urlsplit
    from job_bot.utils.http import ImpersonatingHttpClient
    from test_feed_health import RecordingNotifier
    from test_http import FakeCurlResponse

    cards = [_jobright_card(f"intern-{i}") for i in range(10)] + [
        _jobright_card(f"grad-{i}", title="Software Engineer I - Platform",
                      seniority="Entry Level", employment_type="Full-time")
        for i in range(10)
    ]

    async def public_endpoint(method, url, **kwargs):
        # Independent provider contract: the observed limit is 20, not whatever
        # the client happens to configure. The old count=30 triggers fallback.
        if method != "POST" or int(parse_qs(urlsplit(url).query)["count"][0]) > 20:
            return FakeCurlResponse(400, payload={"success": False, "errorCode": 20000})
        return FakeCurlResponse(200, payload={"success": True, "result": {"jobList": cards}})

    client = ImpersonatingHttpClient(timeout_seconds=20, retries=0)
    request = AsyncMock(side_effect=public_endpoint)
    client._session = SimpleNamespace(request=request)
    notifier = RecordingNotifier()
    fetcher = GitHubFeedFetcher(
        jobright_http_client=client, jobright_notifier=notifier, jobright_proxies=(),
        jobright_link_resolver=SimpleNamespace(enabled=False, resolve=AsyncMock(side_effect=lambda http, jobs: jobs)),
    )
    results = await asyncio.gather(*(
        fetcher.fetch(_jobright_definition(track), _UnusedHttpClient())
        for track in ("internship", "new_grad")
    ))
    assert [len(result.observations) for result in results] == [10, 10]
    assert all(result.degraded_reason is None for result in results)
    request.assert_awaited_once()
    assert parse_qs(urlsplit(request.call_args.args[1]).query)["count"] == ["20"]
    assert request.call_args.kwargs["json"] == build_jobright_public_query()
    assert fetcher.jobright_seconds_until_retry() == 0
    assert not any("degraded" in message for message in notifier.messages)


@pytest.mark.asyncio
async def test_jobright_fetcher_marks_the_listing_fallback_as_degraded() -> None:
    definition = _jobright_definition()

    class BlockedWindowHttpClient:
        async def get_text(self, _url, *, headers):
            return _jobright_html({}, [_jobright_card("intern-1")]), {}, 200

        async def post_json(self, _url, *, json):
            raise RuntimeError(
                "POST https://jobright.ai/swan/recommend/visitor-list/jobs returned 403"
            )

    fetcher = GitHubFeedFetcher(jobright_http_client=BlockedWindowHttpClient())  # type: ignore[arg-type]
    result = await fetcher.fetch(
        definition,
        _UnusedHttpClient(),  # type: ignore[arg-type]
    )

    assert [job.external_id for job in result.observations] == ["intern-1"]
    assert result.rejected == 0
    # A truncated listing snapshot stays usable, but never reports itself as healthy.
    assert result.degraded_reason == "blocked"
    assert "returned 403" in result.degraded_error


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    json.JSONDecodeError("bad JSON", "<html>", 0), ValueError("unexpected response"),
    TypeError("wrong payload type"), KeyError("jobList"),
])
async def test_every_jobright_decode_error_alerts_and_starts_cooldown(monkeypatch, error):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    from test_feed_health import RecordingNotifier

    monkeypatch.setenv("DISCORD_ALERT_USER_ID", "261567689770795009")
    notifier = RecordingNotifier()
    http = SimpleNamespace(
        post_json=AsyncMock(side_effect=error),
        get_text=AsyncMock(return_value=(_jobright_html({}, [_jobright_card("fallback")]), {}, 200)),
    )
    fetcher = GitHubFeedFetcher(jobright_http_client=http, jobright_notifier=notifier, jobright_proxies=())
    result = await fetcher.fetch(_jobright_definition(), _UnusedHttpClient())
    assert result.degraded_reason and type(error).__name__ in result.degraded_error
    assert 3590 < fetcher.jobright_seconds_until_retry() <= 3600
    assert len(notifier.messages) == 1
    assert type(error).__name__ in notifier.messages[0]
    assert "<@261567689770795009>" in notifier.messages[0]
    skipped = await fetcher.fetch(_jobright_definition("new_grad"), _UnusedHttpClient())
    assert skipped.skipped
    http.post_json.assert_awaited_once()
    # A later failed attempt with the identical cause must ping again.
    fetcher._jobright_retry_after = 0
    await fetcher.fetch(_jobright_definition(), _UnusedHttpClient())
    assert len(notifier.messages) == 2


@pytest.mark.asyncio
async def test_jobright_parser_bug_after_http_success_never_announces_health(monkeypatch):
    from test_feed_health import RecordingNotifier

    notifier = RecordingNotifier()
    fetcher = GitHubFeedFetcher(jobright_http_client=_RecordingJobrightClient(), jobright_notifier=notifier)

    def broken_parser(*args):
        raise IndexError("unexpected job field")

    monkeypatch.setattr("job_bot.github_feeds.parse_jobright_public_cards", broken_parser)
    with pytest.raises(IndexError, match="unexpected job field"):
        await fetcher.fetch(_jobright_definition(), _UnusedHttpClient())
    assert fetcher.jobright_seconds_until_retry() > 0
    assert len(notifier.messages) == 2
    assert all("IndexError" in message and "online" not in message for message in notifier.messages)


@pytest.mark.asyncio
async def test_jobright_fallback_parser_failure_is_also_announced(monkeypatch):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    from test_feed_health import RecordingNotifier

    notifier = RecordingNotifier()
    http = SimpleNamespace(post_json=AsyncMock(side_effect=ValueError("primary JSON")),
                           get_text=AsyncMock(return_value=("not a listing", {}, 200)))
    fetcher = GitHubFeedFetcher(jobright_http_client=http, jobright_notifier=notifier, jobright_proxies=())
    from job_bot.utils.http import HttpResponseError
    with pytest.raises(HttpResponseError):
        await fetcher.fetch(_jobright_definition(), _UnusedHttpClient())
    assert fetcher.jobright_seconds_until_retry() > 0
    assert len(notifier.messages) == 2
    assert "primary feed" in notifier.messages[0]
    assert "fallback listing" in notifier.messages[1]


@pytest.mark.asyncio
async def test_jobright_cancellation_is_not_an_error_or_a_fallback(monkeypatch):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    from test_feed_health import RecordingNotifier

    notifier = RecordingNotifier()
    http = SimpleNamespace(post_json=AsyncMock(side_effect=asyncio.CancelledError()), get_text=AsyncMock())
    fetcher = GitHubFeedFetcher(jobright_http_client=http, jobright_notifier=notifier, jobright_proxies=())
    with pytest.raises(asyncio.CancelledError):
        await fetcher.fetch(_jobright_definition(), _UnusedHttpClient())
    assert fetcher.jobright_seconds_until_retry() == 0
    assert notifier.messages == []
    http.get_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_jobright_429_stops_both_tracks_without_fallback_or_proxy_rotation(monkeypatch):
    from test_http import FakeCurlResponse, _impersonating
    from test_feed_health import RecordingNotifier

    monkeypatch.setenv("DISCORD_ALERT_USER_ID", "261567689770795009")
    limited = FakeCurlResponse(429)
    limited.headers["Retry-After"] = "7200"
    client, session = _impersonating([
        limited,
        FakeCurlResponse(200, payload={"success": True, "result": {"jobList": [_jobright_card("intern-1")]}}),
    ], retries=2)
    request = session.request

    async def yielding_request(*args, **kwargs):
        await asyncio.sleep(0)  # Both tracks enter before the shared request finishes.
        return await request(*args, **kwargs)

    session.request = yielding_request
    notifier = RecordingNotifier()
    fetcher = GitHubFeedFetcher(
        jobright_http_client=client, jobright_notifier=notifier,
        jobright_proxies=[_proxy("isp-a.example.com"), _proxy("isp-b.example.com")],
    )
    outcomes = await asyncio.gather(
        fetcher.fetch(_jobright_definition(), _UnusedHttpClient()),
        fetcher.fetch(_jobright_definition("new_grad"), _UnusedHttpClient()),
        return_exceptions=True,
    )
    assert isinstance(outcomes[0], RateLimitError)
    assert outcomes[1].skipped and outcomes[1].degraded_reason == "backoff"
    assert len(session.calls) == 1  # No retry, listing fallback, or second proxy.
    assert session.calls[0]["proxy"] == "http://isp-a.example.com:8080"
    assert 7190 < fetcher.jobright_seconds_until_retry() <= 7200
    assert fetcher._jobright_consecutive_failures == 1
    assert sum("<@261567689770795009>" in message for message in notifier.messages) == 1

    # Once both deadlines expire, the next scheduled attempt can recover normally.
    fetcher._jobright_retry_after = 0
    client._rate_limit_until.clear()
    recovered = await fetcher.fetch(_jobright_definition(), _UnusedHttpClient())
    assert recovered.degraded_reason is None
    assert len(session.calls) == 2
    assert fetcher.jobright_seconds_until_retry() == 0
    assert "<@" not in notifier.messages[-1]


@pytest.mark.asyncio
async def test_jobright_fetcher_stops_contacting_a_refusing_source() -> None:
    definition = _jobright_definition()

    class BlockedWindowHttpClient:
        def __init__(self) -> None:
            self.post_attempts = 0

        async def get_text(self, _url, *, headers):
            return _jobright_html({}, [_jobright_card("intern-1")]), {}, 200

        async def post_json(self, _url, *, json):
            self.post_attempts += 1
            raise TimeoutError("connection timed out")

    client = BlockedWindowHttpClient()
    fetcher = GitHubFeedFetcher(jobright_http_client=client)  # type: ignore[arg-type]
    assert fetcher.jobright_seconds_until_retry() == 0

    first = await fetcher.fetch(definition, _UnusedHttpClient())  # type: ignore[arg-type]

    assert first.degraded_reason == "timeout"
    assert client.post_attempts == 1
    assert 3590 < fetcher.jobright_seconds_until_retry() <= 3600

    # The next poll must not add traffic to a door Jobright has already closed.
    second = await fetcher.fetch(definition, _UnusedHttpClient())  # type: ignore[arg-type]

    assert second.skipped is True
    assert second.degraded_reason == "backoff"
    assert second.observations == []
    assert client.post_attempts == 1


class _UnusedHttpClient:
    """Stands in for the pipeline's shared aiohttp client on a Jobright poll.

    Jobright's requests leave through the fetcher's own Chrome-impersonating client,
    so touching this one at all is the bug worth failing on.
    """

    def __getattr__(self, name: str):
        raise AssertionError(f"Jobright must not use the shared HTTP client ({name})")


class _RecordingJobrightClient:
    """Answers the visitor window per egress address, recording what it was sent."""

    def __init__(self, *, blocked_proxies: tuple[str, ...] = ()) -> None:
        self.blocked_proxies = blocked_proxies
        self.window_calls: list[dict[str, object]] = []
        self.listing_calls: list[dict[str, object]] = []

    async def get_text(self, _url, *, headers, **kwargs):
        self.listing_calls.append(kwargs)
        return _jobright_html({}, [_jobright_card("listing-1")]), {}, 200

    async def post_json(self, _url, *, json, **kwargs):
        self.window_calls.append(kwargs)
        proxy = str(kwargs.get("proxy", ""))
        if any(blocked in proxy for blocked in self.blocked_proxies):
            raise RuntimeError(
                "POST https://jobright.ai/swan/recommend/visitor-list/jobs returned 403"
            )
        return {"success": True, "result": {"jobList": [_jobright_card("intern-1")]}}, {}, 200


def _proxy(host: str, *, credentials: bool = False) -> ProxyEndpoint:
    return ProxyEndpoint(
        url=f"http://{host}:8080",
        username="isp-user" if credentials else None,
        password="isp-secret" if credentials else None,
    )


class _RecordingNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    async def send(self, message: str) -> bool:
        self.messages.append(message)
        return True


@pytest.mark.asyncio
async def test_jobright_announces_boot_rotation_degradation_and_recovery() -> None:
    definition = _jobright_definition()
    notifier = _RecordingNotifier()
    client = _RecordingJobrightClient()
    fetcher = GitHubFeedFetcher(
        jobright_proxies=[_proxy("isp-a.example.com"), _proxy("isp-b.example.com")],
        jobright_notifier=notifier,  # type: ignore[arg-type]
        jobright_http_client=client,  # type: ignore[arg-type]
    )

    await fetcher.fetch(definition, _UnusedHttpClient())  # type: ignore[arg-type]
    assert "Jobright online" in notifier.messages[0]
    assert "isp-a.example.com:8080" in notifier.messages[0]

    # Both addresses start refusing: one rotation, then the degraded announcement.
    client.blocked_proxies = ("isp-a.example.com", "isp-b.example.com")
    fetcher._jobright_window_cards = None
    await fetcher.fetch(definition, _UnusedHttpClient())  # type: ignore[arg-type]

    assert "rotated egress" in notifier.messages[1]
    assert "blocked (HTTP 403) on isp-a.example.com:8080" in notifier.messages[1]
    assert "retrying via isp-b.example.com:8080" in notifier.messages[1]
    # One rotation for two addresses: the exhausted final attempt does not announce
    # a retry it will not make, and reports the address it actually used.
    assert len(notifier.messages) == 3
    assert "Jobright degraded" in notifier.messages[2]
    assert "blocked (HTTP 403) via egress isp-b.example.com:8080" in notifier.messages[2]
    assert f"next attempt in {_format_duration(JOBRIGHT_BLOCK_BACKOFF_STEPS[0])}" in notifier.messages[2]

    # And the all-clear once a window succeeds again.
    client.blocked_proxies = ()
    fetcher._jobright_retry_after = 0.0
    fetcher._jobright_window_cards = None
    await fetcher.fetch(definition, _UnusedHttpClient())  # type: ignore[arg-type]

    assert "Jobright recovered" in notifier.messages[-1]
    assert "1 failed attempt" in notifier.messages[-1]
    assert "isp-b.example.com:8080" in notifier.messages[-1]


@pytest.mark.asyncio
async def test_jobright_reads_its_proxy_pool_from_the_configured_list_file(
    tmp_path, monkeypatch
) -> None:
    listing = tmp_path / "jobright-proxies.txt"
    listing.write_text(
        "# provider export\n198.51.100.10:8080:isp-user:isp-pass\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("JOBRIGHT_PROXY_FILE", str(listing))
    client = _RecordingJobrightClient()

    fetcher = GitHubFeedFetcher(jobright_http_client=client)  # type: ignore[arg-type]
    result = await fetcher.fetch(_jobright_definition(), _UnusedHttpClient())  # type: ignore[arg-type]

    assert result.degraded_reason is None
    assert fetcher.jobright_egress_label() == "198.51.100.10:8080"
    assert client.window_calls[0]["proxy"] == "http://198.51.100.10:8080"
    assert client.window_calls[0]["proxy_auth"] == ("isp-user", "isp-pass")


@pytest.mark.asyncio
async def test_jobright_window_leaves_through_the_configured_isp_proxy() -> None:
    client = _RecordingJobrightClient()
    fetcher = GitHubFeedFetcher(
        jobright_proxies=[_proxy("isp-a.example.com", credentials=True)],
        jobright_http_client=client,  # type: ignore[arg-type]
    )

    result = await fetcher.fetch(_jobright_definition(), _UnusedHttpClient())  # type: ignore[arg-type]

    assert result.degraded_reason is None
    assert [job.external_id for job in result.observations] == ["intern-1"]
    assert client.window_calls[0]["proxy"] == "http://isp-a.example.com:8080"
    assert client.window_calls[0]["proxy_auth"] == ("isp-user", "isp-secret")
    assert fetcher.jobright_egress_label() == "isp-a.example.com:8080"


@pytest.mark.asyncio
async def test_jobright_requests_stay_direct_when_no_proxy_is_configured() -> None:
    client = _RecordingJobrightClient()

    result = await GitHubFeedFetcher(jobright_http_client=client).fetch(  # type: ignore[arg-type]
        _jobright_definition(),
        _UnusedHttpClient(),  # type: ignore[arg-type]
    )

    assert result.degraded_reason is None
    # No proxy configured must mean no proxy keywords at all, not an empty proxy.
    assert client.window_calls == [{}]


@pytest.mark.asyncio
async def test_jobright_rotates_to_the_next_address_when_one_is_blocked() -> None:
    client = _RecordingJobrightClient(blocked_proxies=("isp-a.example.com",))
    fetcher = GitHubFeedFetcher(
        jobright_proxies=[_proxy("isp-a.example.com"), _proxy("isp-b.example.com")],
        jobright_http_client=client,  # type: ignore[arg-type]
    )

    result = await fetcher.fetch(_jobright_definition(), _UnusedHttpClient())  # type: ignore[arg-type]

    # A blocked address costs one retry, not the poll: the window still arrives whole.
    assert result.degraded_reason is None
    assert [job.external_id for job in result.observations] == ["intern-1"]
    assert [call["proxy"] for call in client.window_calls] == [
        "http://isp-a.example.com:8080",
        "http://isp-b.example.com:8080",
    ]
    assert client.listing_calls == []
    assert fetcher.jobright_seconds_until_retry() == 0
    # The working address is kept for the next poll rather than cycling every time.
    assert fetcher.jobright_egress_label() == "isp-b.example.com:8080"


@pytest.mark.asyncio
async def test_jobright_backs_off_once_every_address_is_refused() -> None:
    client = _RecordingJobrightClient(
        blocked_proxies=("isp-a.example.com", "isp-b.example.com")
    )
    fetcher = GitHubFeedFetcher(
        jobright_proxies=[_proxy("isp-a.example.com"), _proxy("isp-b.example.com")],
        jobright_http_client=client,  # type: ignore[arg-type]
    )

    result = await fetcher.fetch(_jobright_definition(), _UnusedHttpClient())  # type: ignore[arg-type]

    assert len(client.window_calls) == 2
    assert result.degraded_reason == "blocked"
    assert [job.external_id for job in result.observations] == ["listing-1"]
    # The snapshot leaves through the address of the last attempt, not a fresh one.
    assert client.listing_calls[0]["proxy"] == "http://isp-b.example.com:8080"
    assert fetcher.jobright_seconds_until_retry() > 0


@pytest.mark.asyncio
async def test_jobright_caps_how_many_addresses_one_poll_may_try() -> None:
    hosts = tuple(f"isp-{index}.example.com" for index in range(10))
    client = _RecordingJobrightClient(blocked_proxies=hosts)
    fetcher = GitHubFeedFetcher(
        jobright_proxies=[_proxy(host) for host in hosts],
        jobright_http_client=client,  # type: ignore[arg-type]
    )

    result = await fetcher.fetch(_jobright_definition(), _UnusedHttpClient())  # type: ignore[arg-type]

    # A large pool must not turn one poll into a burst across every address it owns.
    assert len(client.window_calls) == JOBRIGHT_MAX_EGRESS_ATTEMPTS
    assert result.degraded_reason == "blocked"
    assert fetcher.jobright_seconds_until_retry() > 0
    # The next poll resumes further along the pool instead of re-testing the head.
    assert fetcher.jobright_egress_label() == "isp-2.example.com:8080"


@pytest.mark.asyncio
async def test_jobright_does_not_rotate_addresses_on_a_query_scoped_failure() -> None:
    class MalformedWindowClient(_RecordingJobrightClient):
        async def post_json(self, _url, *, json, **kwargs):
            self.window_calls.append(kwargs)
            return {"success": False}, {}, 200

    client = MalformedWindowClient()
    fetcher = GitHubFeedFetcher(
        jobright_proxies=[_proxy("isp-a.example.com"), _proxy("isp-b.example.com")],
        jobright_http_client=client,  # type: ignore[arg-type]
    )

    result = await fetcher.fetch(_jobright_definition(), _UnusedHttpClient())  # type: ignore[arg-type]

    # An invalid payload repeats identically from every address; burning the pool on
    # it would hide the real cause and spend addresses for nothing.
    assert len(client.window_calls) == 1
    assert result.degraded_reason == "malformed"
    assert fetcher.jobright_egress_label() == "isp-a.example.com:8080"


@pytest.mark.asyncio
async def test_jobright_backoff_clears_after_a_successful_window() -> None:
    definition = _jobright_definition()

    class HealthyHttpClient:
        async def post_json(self, _url, *, json):
            return (
                {"success": True, "result": {"jobList": [_jobright_card("intern-1")]}},
                {},
                200,
            )

    fetcher = GitHubFeedFetcher(jobright_http_client=HealthyHttpClient())  # type: ignore[arg-type]
    fetcher._jobright_consecutive_failures = 3
    fetcher._jobright_retry_after = 0.0

    result = await fetcher.fetch(definition, _UnusedHttpClient())  # type: ignore[arg-type]

    assert result.degraded_reason is None
    assert fetcher.jobright_seconds_until_retry() == 0
    assert fetcher._jobright_consecutive_failures == 0


@pytest.mark.asyncio
async def test_jobright_fetcher_treats_an_empty_window_as_unavailable() -> None:
    definition = _jobright_definition()

    class EmptyWindowHttpClient:
        async def get_text(self, _url, *, headers):
            return _jobright_html({}, [_jobright_card("intern-1")]), {}, 200

        async def post_json(self, _url, *, json):
            return {"success": True, "result": {"jobList": []}}, {}, 200

    result = await GitHubFeedFetcher(jobright_http_client=EmptyWindowHttpClient()).fetch(  # type: ignore[arg-type]
        definition,
        _UnusedHttpClient(),  # type: ignore[arg-type]
    )

    # An empty window is a failed source, not evidence that every role disappeared.
    assert result.degraded_reason == "malformed"
    assert [job.external_id for job in result.observations] == ["intern-1"]


def test_classify_jobright_failure_reads_a_wrapped_proxy_connection_error() -> None:
    # aiohttp phrases a dead proxy as "Cannot connect to host", identical to a dead
    # upstream; only the chained exception type separates the two.
    cause = aiohttp.ClientProxyConnectionError(
        aiohttp.client_reqrep.ConnectionKey(
            "isp-a.example.com", 8080, False, True, None, None, None
        ),
        OSError("Connection refused"),
    )
    wrapped = RuntimeError("HTTP request failed for https://jobright.ai: cannot connect")
    wrapped.__cause__ = cause

    assert classify_jobright_failure(wrapped) == "proxy_error"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (RuntimeError("GET https://jobright.ai returned 403: forbidden"), "blocked"),
        (RuntimeError('{"errorCode":43004}'), "blocked"),
        (
            RuntimeError("HTTP request failed: Cannot connect to proxy isp-a:8080"),
            "proxy_error",
        ),
        (RuntimeError("POST https://jobright.ai returned 407: auth required"), "proxy_error"),
        (RuntimeError("POST https://jobright.ai returned 429"), "throttled"),
        (RuntimeError("POST https://jobright.ai returned 503"), "upstream_error"),
        (TimeoutError("connection timed out"), "timeout"),
        (RuntimeError("visitor API returned an invalid payload"), "malformed"),
        (RuntimeError("something else entirely"), "unavailable"),
    ],
)
def test_classify_jobright_failure_names_the_cause(error: BaseException, expected: str) -> None:
    assert classify_jobright_failure(error) == expected


@pytest.mark.parametrize(("status", "expected"), [
    (400, "http_error"), (401, "http_error"), (403, "blocked"),
    (407, "proxy_error"), (429, "throttled"), (504, "upstream_error"),
    (200, "unavailable"), (None, "unavailable"),
])
@pytest.mark.parametrize("wrapped", [False, True])
def test_jobright_status_is_not_a_timeout_setting(status, expected, wrapped):
    error = HttpResponseError(
        "POST", "https://jobright.ai/jobs", phase="HTTP response",
        observed="request failed", elapsed=0.21, attempts=1, timeout=20,
        status=status, next_step="Try fallback.",
    )
    if wrapped:
        wrapper = RuntimeError("visitor request failed")
        wrapper.__cause__ = error
        error = wrapper
    assert classify_jobright_failure(error) == expected


@pytest.mark.parametrize("status", [None, 200, 503])
def test_jobright_actual_body_timeout_takes_priority_over_received_status(status):
    error = HttpTimeoutError(
        "POST", "https://jobright.ai/jobs", phase="reading response body",
        elapsed=20, attempt_elapsed=20, timeout=aiohttp.ClientTimeout(total=20),
        attempts=1, status=status,
    )
    assert classify_jobright_failure(error) == "timeout"


def test_jobright_backoff_keeps_hourly_cooldown_with_one_minute_polling() -> None:
    steps = [jobright_backoff_seconds(n) for n in range(1, len(JOBRIGHT_BLOCK_BACKOFF_STEPS) + 2)]

    assert set(steps) == {3600}
    assert jobright_backoff_seconds(0) == 60


def test_jobright_taxonomy_ids_are_unique_and_computer_science_scoped() -> None:
    assert len(JOBRIGHT_TAXONOMY_IDS) == len(set(JOBRIGHT_TAXONOMY_IDS))
    # Group 01 is Jobright's software/internet/AI family; 02-01-03 is embedded software.
    assert all(
        taxonomy_id.startswith("01-") or taxonomy_id == "02-01-03"
        for taxonomy_id in JOBRIGHT_TAXONOMY_IDS
    )
    # The listing pages only ever carry the fallback wildcard, which selects nothing
    # specific and is what limited the source to one broad slice.
    assert "00-00-00" not in JOBRIGHT_TAXONOMY_IDS


def test_intern_engine_parser_accepts_structured_jobs_object() -> None:
    definition = FeedDefinition(
        "engine_test",
        "Internship Engine",
        "owner/repo",
        "main",
        "docs/api/jobs.json",
        "internship",
        parse_intern_engine_json,
        trusted_us=True,
    )
    jobs, rejected = parse_intern_engine_json(
        (FIXTURES / "feed_intern_engine.json").read_text(encoding="utf-8"),
        definition,
    )

    assert rejected == 0
    assert len(jobs) == 1
    assert jobs[0].external_id == "greenhouse:example:123"
    assert jobs[0].posted_date == "2026-08-12"
    assert jobs[0].application_url.endswith("?gh_jid=123&utm_source=feed")


@pytest.mark.parametrize("payload", ["", "{}", "[]", "not-json"])
def test_structured_parser_fails_closed_on_bad_or_empty_payload(payload: str) -> None:
    definition = FeedDefinition(
        "bad",
        "Bad",
        "owner/repo",
        "main",
        "jobs.json",
        "internship",
        parse_simplify_json,
    )
    with pytest.raises(ValueError):
        parse_simplify_json(payload, definition)


@pytest.mark.asyncio
async def test_fetcher_sends_validators_and_accepts_304() -> None:
    definition = FeedDefinition(
        "unchanged",
        "Unchanged",
        "owner/repo",
        "main",
        "jobs.json",
        "internship",
        parse_simplify_json,
    )

    class FakeHttpClient:
        headers = None

        async def get_text(self, _url, *, headers):
            self.headers = headers
            return "", {}, 304

    client = FakeHttpClient()
    result = await GitHubFeedFetcher().fetch(
        definition,
        client,  # type: ignore[arg-type]
        etag='"snapshot"',
        last_modified="Wed, 12 Aug 2026 12:00:00 GMT",
    )

    assert result.not_modified
    assert result.observations == []
    assert result.etag == '"snapshot"'
    assert client.headers == {
        "If-None-Match": '"snapshot"',
        "If-Modified-Since": "Wed, 12 Aug 2026 12:00:00 GMT",
    }


def test_jobright_query_never_sends_an_empty_taxonomy_title() -> None:
    # An empty title returns zero rows with success:true and no error code, which is
    # indistinguishable from a genuinely empty window. Only a non-empty title works.
    query = build_jobright_public_query()

    assert query["jobTaxonomyList"], "the endpoint rejects an empty taxonomy list"
    for entry in query["jobTaxonomyList"]:
        assert entry["taxonomyId"] in JOBRIGHT_TAXONOMY_IDS
        assert entry["title"], f"{entry['taxonomyId']} would send an empty title"


def test_jobright_window_with_no_matching_track_is_healthy_not_failed() -> None:
    """One shared window splits into two tracks, so either side can come up empty.

    Jobright indexes in batches, so a window of twenty consecutive internships is an
    ordinary morning. Raising there would mark the feed failed and block the run's
    baseline over a perfectly good fetch.
    """
    internship_definition = _jobright_definition("internship")
    new_grad_definition = _jobright_definition("new_grad")
    cards = [_jobright_card(f"intern-{index}") for index in range(5)]

    internships, _ = parse_jobright_public_cards(cards, internship_definition)
    new_grads, rejected = parse_jobright_public_cards(cards, new_grad_definition)

    assert [job.external_id for job in internships] == [f"intern-{i}" for i in range(5)]
    assert new_grads == []
    assert rejected == 5


def test_jobright_empty_window_is_still_a_failed_source() -> None:
    # An empty window means the API returned nothing, which is not the same as a
    # window that held nothing for this track. That guard must not be weakened.
    with pytest.raises(ValueError, match="produced no public job cards"):
        parse_jobright_public_cards([], _jobright_definition("internship"))


@pytest.mark.parametrize('now, age, expected', [
    ('2026-03-31', '1mo', '2026-02-28'),
    ('2024-03-31', '1mo', '2024-02-29'),
    ('2024-02-29', '1y', '2023-02-28'),
    ('2026-01-31', '3mo', '2025-10-31'),
    ('2026-03-31', 'unknown', None),
])
def test_relative_month_ages_handle_calendar_boundaries(monkeypatch, now, age, expected):
    from datetime import datetime
    from job_bot.github_feeds import _age_date

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(now).replace(tzinfo=tz)

    monkeypatch.setattr('job_bot.github_feeds.datetime', Clock)
    assert _age_date(age) == expected
