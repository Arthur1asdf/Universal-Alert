"""New adapters through persistence, normal publishing, and direct-channel mirrors."""
from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.feed_publisher import TrackChannelPublisher
from test_abbott_company_source import client as abbott_client, job as abbott_job
from test_robinhood_company_source import client as robinhood_client, payload as robinhood_payload
from test_epic_company_source import client as epic_client
from test_leidos_company_source import client as leidos_client, record as leidos_record
from test_apple_company_source import client as apple_client, details as apple_details
from test_amd_company_source import client as amd_client, job as amd_job
from test_doordash_company_source import client as doordash_client, job as doordash_job, board as doordash_board
from test_axiomspace_company_source import client as axiomspace_client, job as axiomspace_job, clone as axiomspace_clone
from test_blueorigin_company_source import client as blueorigin_client, job as blueorigin_job, clone as blueorigin_clone
from test_ebay_company_source import client as ebay_client, student as ebay_student
from test_riot_company_source import client as riot_client, job as riot_job, board as riot_board
from test_google_company_source import client as google_client, job as google_job
from test_dropbox_company_source import client as dropbox_client, job as dropbox_job, board as dropbox_board
from test_twilio_company_source import client as twilio_client, job as twilio_job
from test_micron_company_source import client as micron_client, job as micron_job
from test_meta_company_source import client as meta_client, job as meta_job, INTERN as META_INTERN, GRAD as META_GRAD, MISSING as META_MISSING
from test_uber_company_source import client as uber_client, job as uber_job, intern as uber_intern
from test_waymo_company_source import client as waymo_client, job as waymo_job, graduate as waymo_graduate
from test_added_company_sources import (
    adobe_client, adobe_job, capital_client, capital_detail, capital_row, notion_client,
    load as added_load,
)
from test_feed_publisher_mvp import FakeChannel, FakeClient, direct_posts


@pytest.mark.asyncio
@pytest.mark.parametrize('source_key', ['abbott', 'robinhood', 'epic', 'apple', 'adobe', 'capitalone', 'notion', 'leidos', 'waymo', 'doordash', 'riot', 'google', 'dropbox', 'amd', 'uber', 'micron', 'twilio', 'meta', 'blueorigin', 'axiomspace', 'ebay'])
async def test_two_pass_dates_tracks_primary_and_direct_copies(config_factory, source_key, monkeypatch):
    config = replace(config_factory(), direct_scraper_intern_channel=333, direct_scraper_new_grad_channel=444)
    today = datetime.now(ZoneInfo(config.schedule_timezone)).replace(hour=12).isoformat()
    yesterday = (datetime.fromisoformat(today) - timedelta(days=1)).isoformat()
    if source_key == 'abbott':
        intern = abbott_job(postedDate=today)
        grad = abbott_job(title='Software Engineer New Grad', jobId='42', postedDate=today,
                          applyUrl=intern['applyUrl'].replace('31159432', '42'))
        old = abbott_job(jobId='43', postedDate=yesterday, applyUrl=intern['applyUrl'].replace('31159432', '43'))
        http = abbott_client(rows=[intern, grad, old], details={j['jobId']: j for j in [intern, grad, old]})
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'robinhood':
        data = robinhood_payload()
        for row in data['jobs']:
            row['first_published'] = today if row['id'] in {8142961, 8199973} else yesterday
        http = robinhood_client(data)
        expected, suppressed, interns, grads = 5, 3, 1, 1
    elif source_key == 'apple':
        records = apple_details()
        for key, record in records.items():
            record['postDateInGMT'] = yesterday if key == '200664330' else today
        http = apple_client(records=records)
        expected, suppressed, interns, grads = 5, 1, 1, 3
    elif source_key == 'adobe':
        intern = adobe_job(postedDate=today)
        grad = adobe_job('R172085', postedDate=today)
        old = adobe_job(jobId='R42', postedDate=yesterday,
                        applyUrl=intern['applyUrl'].replace('R172064', 'R42'))
        http = adobe_client([intern, grad, old])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'capitalone':
        intern = capital_detail(datePosted=today[:10])
        grad = capital_detail(title='Software Engineer New Grad', datePosted=today[:10],
                              description='Software engineering for new graduates.',
                              url=intern['url'].replace('101041287424', '42'))
        old = capital_detail(datePosted=yesterday[:10], url=intern['url'].replace('101041287424', '43'))
        http = capital_client([(capital_row(intern), intern), (capital_row(grad, '42'), grad),
                               (capital_row(old, '43'), old)])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'leidos':
        # Real records with synthetic source publication dates for delivery tests.
        records = []
        for req, original, target in [
            ('R-00193933', 'October 6, 2026', today),
            ('R-00190248', 'August 24, 2026', today),
            ('R-00190766', 'August 27, 2026', yesterday),
        ]:
            row, detail = leidos_record(req)
            date = datetime.fromisoformat(target)
            detail['jobDescription'] = detail['jobDescription'].replace(
                original, f'{date:%B} {date.day}, {date.year}')
            records.append((row, detail))
        http = leidos_client(records)
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'amd':
        intern = amd_job(posted_date=today)
        grad = amd_job('85806', posted_date=today)
        old = amd_job('91767', posted_date=yesterday)
        http = amd_client([intern, grad, old])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'twilio':
        # Both positive tracks are synthetic; current live roles require experience.
        intern = twilio_job(efcustomTextPostDate=[today[:10]])
        grad = twilio_job(id=42, name='Software Engineer New Grad', efcustomTextPostDate=[today[:10]])
        old = twilio_job(id=43, efcustomTextPostDate=[yesterday[:10]])
        http = twilio_client([intern, grad, old])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'meta':
        # Real roles with controlled dates; one missing page between valid jobs.
        http = meta_client({META_INTERN: meta_job(datePosted=today), META_MISSING: None,
            META_GRAD: meta_job(META_GRAD, datePosted=today),
            '999999': meta_job(datePosted=yesterday)})
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'micron':
        # Real intern/graduate records; dates/third identity controlled for delivery.
        now_stamp = int(datetime.fromisoformat(today).timestamp())
        old_stamp = int(datetime.fromisoformat(yesterday).timestamp())
        intern = micron_job('44449242', postedTs=now_stamp)
        grad = micron_job(postedTs=now_stamp)
        old = micron_job(id=43, postedTs=old_stamp)
        http = micron_client([intern, grad, old])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'uber':
        intern = uber_intern(ExternalPostedStartDate=today)
        grad = uber_job(ExternalPostedStartDate=today)
        old = uber_job('301355', ExternalPostedStartDate=yesterday)
        http = uber_client([intern, grad, old])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'doordash':
        # Real postings; only dates change to exercise delivery boundaries.
        intern = doordash_job(first_published=today)
        grad = doordash_job(8163709, first_published=today)
        old = doordash_job(8263774, first_published=yesterday)
        http = doordash_client(doordash_board(intern, grad, old))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'axiomspace':
        # No live graduate opening; dates and graduate record are synthetic.
        intern = axiomspace_job(startDate=today[:10])
        grad = axiomspace_clone(42, title='Software Engineer New Grad', startDate=today[:10],
            jobDescription='New graduates welcome. 0-2 years of professional experience.')
        old = axiomspace_clone(43, startDate=yesterday[:10])
        http = axiomspace_client([intern, grad, old])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'blueorigin':
        intern = blueorigin_job(startDate=today[:10])
        grad = blueorigin_job('R71326', startDate=today[:10])
        old = blueorigin_clone(43, startDate=yesterday[:10])
        http = blueorigin_client([intern, grad, old])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'riot':
        # Live internship; graduate and old identity/date variants are synthetic.
        intern = riot_job(first_published=today)
        grad = riot_job(id=42, title='Software Engineer New Grad', first_published=today,
            content='<p>New graduates welcome. 0-2 years of professional experience.</p>',
            absolute_url='https://www.riotgames.com/en/work-with-us/job/42?gh_jid=42')
        old = riot_job(id=43, first_published=yesterday,
            absolute_url='https://www.riotgames.com/en/work-with-us/job/43?gh_jid=43')
        http = riot_client(riot_board(intern, grad, old))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'google':
        from job_bot.company_sources.companies.google import GoogleSource
        intern = google_job()
        grad = google_job('96109534967145158')
        old = google_job('97352132356645574')
        # Real roles remain undated. One synthetic known historical observation
        # proves shared date suppression independently of Google's unknown dates.
        for row in (intern, grad, old):
            row[15][1] = 'Please complete your application before February 26, 2099.'
        original = GoogleSource.to_observation
        monkeypatch.setattr(GoogleSource, 'to_observation', classmethod(
            lambda cls, row: replace(original(row), posted_date=yesterday)
            if row[0] == old[0] else original(row)))
        http = google_client([intern, grad, old])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'dropbox':
        # Both positive tracks are synthetic; live inventory has no eligible roles.
        intern = dropbox_job(first_published=today)
        grad = dropbox_job(id=42, title='Software Engineer New Grad', first_published=today,
                           absolute_url='https://jobs.dropbox.com/listing/42?gh_jid=42')
        old = dropbox_job(id=43, first_published=yesterday,
                          absolute_url='https://jobs.dropbox.com/listing/43?gh_jid=43')
        http = dropbox_client(dropbox_board(intern, grad, old))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'ebay':
        # Both live tracks, with synthetic dates and one older identity.
        intern = ebay_student()
        grad = ebay_student('20f54c3a')
        old = ebay_student(publicId='00000043')
        for record, date in [(intern, today), (grad, today), (old, yesterday)]:
            record['overview']['datePosted'] = datetime.fromisoformat(date).strftime('%b %d, %Y')
        http = ebay_client([intern, grad, old], [])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'waymo':
        # Real internship and synthetic eligible graduate, with controlled dates.
        intern = waymo_job(first_published=today)
        grad = waymo_graduate(first_published=today)
        old = waymo_job(8234553, first_published=yesterday)
        http = waymo_client({'jobs': [intern, grad, old], 'meta': {'total': 3}})
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'notion':
        data = added_load('notion_jobs.json')
        for row in data['jobs']:
            row['publishedAt'] = today if ('Data Science Intern' in row['title'] or 'New Grad' in row['title']) else yesterday
        http = notion_client(data)
        expected, suppressed, interns, grads = 5, 3, 1, 1
    else:
        http = epic_client()  # Real undated internships follow shared No time policy.
        expected, suppressed, interns, grads = 2, 0, 2, 0
    database = Database(config.sqlite_db_path)
    await database.initialize()
    channels = {i: FakeChannel([], channel_id=i) for i in [111, 222, 333, 444]}
    publisher = TrackChannelPublisher(config, database)
    publisher.bind_client(FakeClient(channels))
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        first = await runner.run(source_key, http)
        assert first.baseline_completed and not first.failure_details
        assert first.canonical_created == expected
        assert first.deliveries_suppressed == suppressed
        assert first.deliveries_queued == interns + grads
        second = await runner.run(source_key, http)
        assert second.duplicates == (0 if source_key == 'meta' else expected)
        assert second.canonical_created == second.deliveries_queued == 0
        state = await database.get_feed_state('company_api_' + source_key)
        assert state['baseline_complete'] and not state['last_error']
        assert all(not c.sent for c in channels.values())
        assert await publisher.publish_pending() == (interns + grads, 0)
        assert len(channels[111].sent) == len(direct_posts(channels[333])) == interns
        assert len(channels[222].sent) == len(direct_posts(channels[444])) == grads
        for primary, mirror in [(111, 333), (222, 444)]:
            assert {e.footer.text: e.to_dict() for e in channels[primary].sent} == {e.footer.text: e.to_dict() for e in direct_posts(channels[mirror])}
            assert all('DS-1' in e.footer.text for e in channels[primary].sent)
            if source_key in {'waymo', 'doordash', 'riot', 'dropbox', 'amd', 'uber', 'micron', 'twilio', 'meta', 'blueorigin', 'axiomspace', 'ebay'}:
                all_jobs = [embed for thread in channels[mirror].extra_threads for embed in thread.sent]
                assert {e.footer.text: e.to_dict() for e in all_jobs} == {
                    e.footer.text: e.to_dict() for e in channels[primary].sent}
                assert len(all_jobs) == len(channels[primary].sent)
        assert await publisher.publish_pending() == (0, 0)
    finally:
        await database.close()
