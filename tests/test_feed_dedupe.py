from __future__ import annotations

from dataclasses import asdict, replace

import pytest

from job_bot.database import Database
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import sanitize_application_url
from job_bot.utils.normalization import normalize_job_posting, url_fingerprint


async def _ingest(database, observation, *, suppress=False, channel_id=111):
    observation = replace(
        observation, application_url=sanitize_application_url(observation.application_url).url,
    )
    job = normalize_job_posting(observation.to_job_posting())
    return await database.ingest_feed_job(
        job=job, source_id=observation.source_id, external_id=observation.external_id,
        source_label=observation.source_label, source_url=observation.source_url,
        source_ref=observation.source_ref, posted_date=observation.posted_date,
         channel_id=channel_id, suppress_delivery=suppress,
    )


def _observation(source, external_id, url, **changes):
    return replace(JobObservation(
        source_id=source, source_label=source, source_url=f"https://example.com/{source}",
        external_id=external_id, company="Example Corp", title="Software Engineer Intern",
        locations=["Austin, TX"], application_url=url, track="internship", cycle="Summer 2027",
    ), **changes)


@pytest.mark.asyncio
@pytest.mark.parametrize("second_url", [
    "HTTPS://EXAMPLE.COM/Jobs/AbC?JobId=XyZ",
    "https://example.com/jobs/abc?JobId=XyZ",
    "https://example.com/Jobs/AbC?jobid=xyz",
    "https://example.com/JOBS/ABC?JOBID=XYZ&utm_source=other#apply",
])
async def test_url_case_variants_share_one_delivery_and_preserve_link(config_factory, second_url):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    original_url = "https://example.com/Jobs/AbC?JobId=XyZ"
    try:
        first = await _ingest(database, _observation("a", "1", original_url))
        second = await _ingest(database, _observation(
            "b", "2", second_url, track="new_grad",
        ), channel_id=222)
        assert second.duplicate and not second.created
        assert first.canonical_id == second.canonical_id
        assert await database.get_delivery_counts() == {"pending": 1}
        stored = await database.find_by_url(second_url)
        assert stored.id == first.canonical_id
        assert stored.canonical_url == second_url
        assert url_fingerprint(original_url) == url_fingerprint(second_url)
        assert url_fingerprint(original_url) != url_fingerprint(original_url + "2")
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {}, {"title": "Data Scientist"}, {"company": "Different Company"},
    {"locations": ["Boston, MA"]}, {"locations": ["Austin, TX", "Boston, MA"]},
    {"track": "new_grad"}, {"cycle": "Winter 2028"}, {"posted_date": "2030-01-01"},
    {"title": "Completely Different", "company": "Other", "locations": ["Seattle, WA"],
     "track": "new_grad", "cycle": "2029", "posted_date": "2029-08-01"},
])
async def test_same_url_dedupes_even_when_feed_metadata_differs(config_factory, changes):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    try:
        first = await _ingest(database, _observation("a", "1", "https://example.com/jobs/123"))
        second = await _ingest(database, _observation("b", "2", "https://example.com/jobs/123", **changes))
        assert first.created and not second.created
        assert first.canonical_id == second.canonical_id
        assert await database.get_delivery_counts() == {"pending": 1}
        assert (await database.get_stats())["total_jobs_found"] == 2
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("urls", [
    ("https://example.com/jobs/1", "https://example.com/jobs/2"),
    ("https://boards.greenhouse.io/example/jobs/123", "https://careers.example.com/job?gh_jid=123"),
    ("https://example.com/jobs/123", "https://jobright.ai/jobs/info/abc123"),
    ("https://example.com/jobs?id=1", "https://example.com/jobs?id=2"),
])
@pytest.mark.parametrize("same_source_id", [False, True])
async def test_different_urls_are_distinct_even_with_same_role_and_source_id(config_factory, urls, same_source_id):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    try:
        first = await _ingest(database, _observation("a", "1", urls[0]))
        second = await _ingest(database, _observation(
            "a" if same_source_id else "b", "1" if same_source_id else "2", urls[1],
        ))
        assert first.created and second.created
        assert first.canonical_id != second.canonical_id
        assert await database.get_delivery_counts() == {"pending": 2}
        # Returning to the first URL still finds its original job, despite reused IDs.
        again = await _ingest(database, _observation("a", "1", urls[0]))
        assert not again.created and again.canonical_id == first.canonical_id
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_tracking_changes_and_restart_never_resend_a_sent_url(config_factory):
    path = config_factory().sqlite_db_path
    database = Database(path)
    await database.initialize()
    observation = _observation("a", "1", "https://example.com/Jobs/AbC?utm_source=github")
    first = await _ingest(database, observation)
    delivery = (await database.list_deliveries_for_send(111))[0]
    await database.mark_delivery_sent(
        delivery_id=delivery["id"], canonical_id=first.canonical_id,
        track="internship", channel_id=111, message_id=999,
    )
    # The old column may contain a metadata fingerprint. It is never consulted for matching.
    database._connection.execute(
        "UPDATE canonical_jobs SET dedupe_fingerprint = ? WHERE id = ?",
        ("old-role-fingerprint:posted:2026-01-01", first.canonical_id),
    )
    database._connection.commit()
    await database.close()
    database = Database(path)
    await database.initialize()
    try:
        again = await _ingest(database, _observation(
            "jobright_internships", "other", "https://example.com/jobs/abc?utm_source=jobright",
            posted_date="2030-01-01", locations=["Austin, Texas, United States"],
        ), channel_id=222)
        assert not again.created and again.canonical_id == first.canonical_id
        assert await database.get_delivery_counts() == {"sent": 1}
        assert await database.list_deliveries_for_send(111) == []
        assert await database.list_deliveries_for_send(222) == []
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_previously_observed_url_survives_historical_metadata_merge(config_factory):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    try:
        first = await _ingest(database, _observation("a", "1", "https://example.com/jobs/1"))
        second = await _ingest(database, _observation("b", "2", "https://example.com/jobs/2"))
        delivery = next(d for d in await database.list_deliveries_for_send(111)
                        if d["canonical_id"] == second.canonical_id)
        await database.mark_delivery_sent(
            delivery_id=delivery["id"], canonical_id=second.canonical_id,
            track="internship", channel_id=111, message_id=777,
        )
        # Reproduce pre-upgrade metadata deduplication while retaining observed URLs.
        database._merge_feed_canonicals_locked([first.canonical_id, second.canonical_id])
        database._connection.commit()
        alias = await database.find_by_url("https://example.com/JOBS/2")
        assert alias.id == first.canonical_id
        again = await _ingest(database, _observation("c", "3", "https://example.com/JOBS/2"))
        assert again.canonical_id == first.canonical_id and not again.created
        assert await database.get_delivery_counts() == {"sent": 1}
        # A new URL with those very same details must not join the historical group.
        new = await _ingest(database, _observation("a", "1", "https://example.com/jobs/3"))
        assert new.created and new.canonical_id != first.canonical_id
        assert await database.get_delivery_counts() == {"sent": 1, "pending": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_old_location_split_for_same_url_preserves_sent_delivery_when_consolidated(config_factory):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    try:
        first = await _ingest(database, _observation("a", "1", "https://example.com/jobs/1"))
        second = await _ingest(database, _observation("b", "2", "https://example.com/jobs/2"))
        delivery = next(d for d in await database.list_deliveries_for_send(111)
                        if d["canonical_id"] == second.canonical_id)
        await database.mark_delivery_sent(
            delivery_id=delivery["id"], canonical_id=second.canonical_id,
            track="internship", channel_id=111, message_id=888,
        )
        database._connection.execute(
            "UPDATE canonical_jobs SET canonical_url = ? WHERE id = ?",
            ("https://example.com/JOBS/1", second.canonical_id),
        )
        database._connection.commit()
        again = await _ingest(database, _observation("c", "3", "https://example.com/jobs/1"))
        assert not again.created and again.merged_canonical_ids == [second.canonical_id]
        assert await database.get_delivery_counts() == {"sent": 1}
        assert (await database.get_post_records_for_canonical(first.canonical_id))[0]["message_id"] == "888"
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_baseline_and_legacy_post_history_remain_effective(config_factory):
    path = config_factory().sqlite_db_path
    database = Database(path)
    await database.initialize()
    observation = _observation("a", "1", "https://example.com/jobs/123")
    first = await _ingest(database, observation, suppress=True)
    canonical_id = first.canonical_id
    assert first.created
    ingested = await _ingest(database, observation, suppress=True)
    assert ingested.canonical_id == canonical_id and not ingested.created
    assert await database.get_delivery_counts() == {"suppressed": 1}
    await database.close()


@pytest.mark.asyncio
async def test_sqlite_upgrade_retires_non_url_keys_without_erasing_jobs(config_factory):
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    path = config_factory().sqlite_db_path
    database = Database(path)
    await database.initialize()
    original = await _ingest(database, _observation("a", "1", "https://example.com/jobs/123"))
    migration = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("20261003_0013").module
    database._connection.executescript(migration.REMOVED_POSTGRES_SCHEMA.replace("BIGINT", "INTEGER"))
    database._connection.executescript("CREATE TABLE github_repo_state (repository TEXT); CREATE TABLE board_seeds (token TEXT);")
    database._connection.execute(
        "INSERT INTO fingerprints VALUES (?, ?, ?, ?)", ("ats:123", original.canonical_id, "ats", "2026-01-01"),
    )
    database._connection.commit()
    await database.close()
    database = Database(path)
    try:
        await database.initialize()
        await database.initialize()
        tables = {row[0] for row in database._connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert tables - {"sqlite_sequence"} == {
            "canonical_jobs", "feed_state", "app_state", "notification_preferences",
        }
        again = await _ingest(database, _observation("b", "2", "https://example.com/jobs/123"))
        assert not again.created and again.canonical_id == original.canonical_id
        assert await database.get_delivery_counts() == {"pending": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_reused_source_id_keeps_dates_and_attribution_on_each_url(config_factory):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    try:
        first = await _ingest(database, _observation(
            "a", "reused", "https://example.com/jobs/1", posted_date="2020-01-01",
        ))
        second = await _ingest(database, _observation("a", "reused", "https://example.com/jobs/2"))
        assert first.canonical_id != second.canonical_id
        old = await database.get_feed_observation_metadata(first.canonical_id)
        new = await database.get_feed_observation_metadata(second.canonical_id)
        assert old["posted_date"] == "2020-01-01" and old["source_labels"] == ["a"]
        assert new["posted_date"] is None and new["source_labels"] == ["a"]
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('urls', [
    ('https://job-boards.greenhouse.io/robinhood/jobs/8142961',
     'https://job-boards.greenhouse.io/embed/job_app?for=robinhood&token=8142961'),
    ('https://leidos.wd5.myworkdayjobs.com/external/job/Arlington-VA/Software-Engineer-Intern_R-00193933',
     'https://leidos.wd5.myworkdayjobs.com/External/job/Arlington-VA/Software-Engineer-Intern_R-00193933'),
    ('https://leidos.wd5.myworkdayjobs.com/External/job/Arlington-VA/Software-Engineer-Intern_R-00193933',
     'https://leidos.wd5.myworkdayjobs.com/en-US/External/job/Arlington-VA/Engineer_R-00193933/apply'),
])
async def test_same_job_identity_and_metadata_dedupes_different_urls(config_factory, urls):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    try:
        first = await _ingest(database, _observation('a', '1', urls[0], company='Leidos', locations=['Arlington, VA']))
        second = await _ingest(database, _observation('b', '2', urls[1], company='LEIDOS', locations=['Arlington, Virginia, United States']))
        assert first.canonical_id == second.canonical_id and second.duplicate
        assert await database.get_delivery_counts() == {'pending': 1}
        assert (await database.find_by_url(urls[0])).id == first.canonical_id
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('alias_first', [False, True])
@pytest.mark.parametrize('second_url', [
    'https://example.com/jobs/12345', 'https://example.com/details/12345',
])
async def test_company_acronym_matches_legacy_sent_job_after_restart(config_factory, alias_first, second_url):
    path = config_factory().sqlite_db_path
    database = Database(path)
    await database.initialize()
    full, alias = 'Electronic Arts', 'Electronic Arts (EA)'
    first_company, next_company = (alias, full) if alias_first else (full, alias)
    try:
        first = await _ingest(database, _observation(
            'a', '1', 'https://example.com/jobs/12345', company=first_company,
        ))
        await database.mark_delivery_sent(
            delivery_id=first.canonical_id, canonical_id=first.canonical_id,
            track='internship', channel_id=111, message_id=999,
        )
        # Reproduce a key written before parenthesized acronyms were normalized.
        database._connection.execute(
            'UPDATE canonical_jobs SET normalized_company=? WHERE id=?',
            ('electronic arts ea' if alias_first else 'electronic arts', first.canonical_id),
        )
        database._connection.commit()
        await database.close()
        database = Database(path)
        await database.initialize()
        await database.initialize()  # Key refresh is safe to repeat.
        again = await _ingest(database, _observation('b', '2', second_url, company=next_company))
        assert again.duplicate and again.canonical_id == first.canonical_id
        assert await database.get_delivery_counts() == {'sent': 1}
        assert await database.list_deliveries_for_send(111) == []
        stored = (await database.get_canonical_jobs([first.canonical_id]))[0]
        assert stored.company == first_company
        assert stored.normalized_company == 'electronic arts'
        assert (await database.list_sent_postings(111))[0]['message_id'] == '999'
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('missing', [{'company': ''}, {'title': 'Unknown'}, {'locations': []}])
@pytest.mark.parametrize('sparse_first', [True, False])
async def test_missing_metadata_uses_available_fields_and_enriches_record(config_factory, missing, sparse_first):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    url = 'https://example.com/jobs/12345'
    sparse = _observation('a', '1', url, **missing)
    full = _observation('b', '2', url)
    try:
        first = await _ingest(database, sparse if sparse_first else full)
        again = await _ingest(database, full if sparse_first else sparse)
        assert again.duplicate and first.canonical_id == again.canonical_id
        stored = await database.find_by_url(url)
        assert stored.company == full.company and stored.title == full.title
        assert stored.location == 'Austin, TX'
        conflict = await _ingest(database, _observation('c', '3', url, locations=['Boston, MA']))
        assert conflict.duplicate
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_same_link_with_different_or_missing_cities_stays_one_job(config_factory):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    url = 'https://example.com/jobs/12345'
    try:
        austin = await _ingest(database, _observation('a', '1', url))
        boston = await _ingest(database, _observation('b', '2', url, locations=['Boston, MA']))
        unknown = await _ingest(database, _observation('c', '3', url, locations=[]))
        assert len({austin.canonical_id, boston.canonical_id, unknown.canonical_id}) == 1
        assert (await database.get_stats())['total_canonical_jobs'] == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_enriched_sparse_record_keeps_same_link_identity(config_factory):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    url = 'https://example.com/jobs/12345'
    try:
        sparse = await _ingest(database, _observation('a', '1', url, locations=[]))
        austin = await _ingest(database, _observation('b', '2', url))
        assert sparse.canonical_id == austin.canonical_id
        boston = await _ingest(database, _observation('c', '3', url, locations=['Boston, MA']))
        unknown = await _ingest(database, _observation('d', '4', url, locations=[]))
        assert unknown.duplicate and unknown.canonical_id == austin.canonical_id == boston.canonical_id
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('sparse_first', [False, True])
@pytest.mark.parametrize('locations, incoming, enriched, conflict', [
    (['Yorktown Heights, US'], ['Yorktown Heights, NY'], ['Yorktown Heights, NY'], ['Yorktown Heights, NJ']),
    (['Austin, TX', 'Boston, US'], ['Austin, US', 'Boston, MA'], ['Austin, TX', 'Boston, MA'], ['Austin, TX', 'Boston, NY']),
])
async def test_missing_state_preserves_receipt_and_retains_new_state_after_restart(
    config_factory, sparse_first, locations, incoming, enriched, conflict,
):
    path = config_factory().sqlite_db_path
    database = Database(path)
    await database.initialize()
    url = 'https://careers.ibm.com/en_US/careers/JobDetail?jobId=133504'
    fields = dict(company='IBM', title='Quantum Infrastructure Intern 2027 - SRE')
    sparse = _observation('company_api_ibm', '133504', url, locations=locations, **fields)
    full = _observation('jobright', '6ad64c7452aa6152bb693832', url, locations=incoming, **fields)
    try:
        first = await _ingest(database, sparse if sparse_first else full)
        await database.mark_delivery_sent(delivery_id=first.canonical_id, canonical_id=first.canonical_id,
                                         track='internship', channel_id=111, message_id=999)
        await database.close()
        database = Database(path)
        await database.initialize()
        again = await _ingest(database, full if sparse_first else sparse)
        assert again.duplicate and again.canonical_id == first.canonical_id
        assert await database.get_delivery_counts() == {'sent': 1}
        assert await database.list_deliveries_for_send(111) == []
        stored = (await database.get_canonical_jobs([first.canonical_id]))[0]
        assert stored.location == ' | '.join(enriched)
        assert set(stored.source_names) == {'company_api_ibm', 'jobright'}
        assert (await database.list_sent_postings(111))[0]['message_id'] == '999'
        await database.close()
        database = Database(path)
        await database.initialize()
        # Once learned, a state must not be forgotten by later city-only input.
        assert (await _ingest(database, sparse)).duplicate
        different = await _ingest(database, _observation('other', '3', url, locations=conflict, **fields))
        assert different.duplicate and different.canonical_id == first.canonical_id
        # Location discrepancies cannot trigger another delivery for this link.
        ambiguous = await _ingest(database, sparse)
        assert ambiguous.duplicate
        assert (await database.get_stats())['total_canonical_jobs'] == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_merging_legacy_missing_state_duplicates_retains_known_state(config_factory):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    url = 'https://example.com/jobs/133504'
    try:
        sparse = await _ingest(database, _observation('a', '1', url, locations=['Springfield, US']))
        full = await _ingest(database, _observation('b', '2', 'https://example.com/jobs/133505', locations=['Springfield, IL']))
        # Reproduce two rows created before missing-state matching was supported.
        database._connection.execute('UPDATE canonical_jobs SET canonical_url=? WHERE id=?', (url, full.canonical_id))
        database._connection.commit()
        merged = await _ingest(database, _observation('a', '1', url, locations=['Springfield, US']))
        assert merged.canonical_id == sparse.canonical_id
        assert merged.merged_canonical_ids == [full.canonical_id]
        assert (await database.find_by_url(url)).location == 'Springfield, IL'
        conflict = await _ingest(database, _observation('c', '3', url, locations=['Springfield, MA']))
        assert conflict.duplicate
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_netflix_direct_receipt_blocks_jobright_extra_city_after_restart(config_factory):
    path = config_factory().sqlite_db_path
    database = Database(path)
    await database.initialize()
    url = 'https://explore.jobs.netflix.net/careers/job/790318904468'
    fields = dict(company='Netflix', title='Software Engineer Intern - Summer 2027')
    try:
        direct = await _ingest(database, _observation(
            'company_api_netflix', '790318904468', url,
            locations=['Los Gatos,California,United States of America'], **fields,
        ))
        await database.mark_delivery_sent(
            delivery_id=direct.canonical_id, canonical_id=direct.canonical_id,
            track='internship', channel_id=111, message_id=999,
        )
        await database.close()
        database = Database(path)
        await database.initialize()
        jobright = await _ingest(database, _observation(
            'jobright_internships', 'jobright-netflix', url,
            locations=['Los Gatos, CA', 'Los Angeles, CA'], **fields,
        ))
        assert jobright.duplicate and jobright.canonical_id == direct.canonical_id
        assert await database.get_delivery_counts() == {'sent': 1}
        assert await database.list_deliveries_for_send(111) == []
        stored = (await database.get_canonical_jobs([direct.canonical_id]))[0]
        assert stored.canonical_url == url
        assert set(stored.source_names) == {'company_api_netflix', 'jobright_internships'}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_direct_display_snapshot_excludes_merged_aggregator_fields(config_factory):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    try:
        url = 'https://example.com/jobs/123'
        first = await _ingest(database, _observation('jobright_internships', 'a', url,
            title='Aggregator title', locations=['Boston, MA']))
        delivery = (await database.list_deliveries_for_send(111))[0]
        assert await database.get_direct_card(delivery['marker']) is None
        await _ingest(database, _observation('company_api_example', 'b', url,
            title='Direct title', locations=['Seattle, WA'], posted_date='2026-10-20',
            raw_data={'company_logo_url': 'https://example.com/logo.png'}))
        job, metadata = await database.get_direct_card(delivery['marker'])
        assert job.id == first.canonical_id
        assert (job.title, job.location, job.canonical_url) == ('Direct title', 'Seattle, WA', url)
        assert job.source_names == ['company_api_example']
        assert metadata == {'posted_date': '2026-10-20', 'company_logo_url': 'https://example.com/logo.png'}
        assert (await database.get_canonical_job_by_marker(delivery['marker'])).title == 'Aggregator title'
    finally:
        await database.close()
