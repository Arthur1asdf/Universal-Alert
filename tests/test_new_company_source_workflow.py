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
from test_zipline_company_source import client as zipline_client, job as zipline_job, board as zipline_board
from test_ziprecruiter_company_source import client as ziprecruiter_client, job as ziprecruiter_job, board as ziprecruiter_board
from test_snowflake_company_source import client as snowflake_client, job as snowflake_job, board as snowflake_board, INTERN as SNOW_INTERN, OLD as SNOW_OLD
from test_drw_company_source import client as drw_client, job as drw_job, board as drw_board
from test_whatnot_company_source import client as whatnot_client, job as whatnot_job, GRAD as WHATNOT_GRAD, OLD as WHATNOT_OLD
from test_rippling_company_source import client as rippling_client, job as rippling_job, GRAD as RIPPLING_GRAD
from test_spotify_company_source import client as spotify_client, job as spotify_job, GRAD as SPOTIFY_GRAD, OLD as SPOTIFY_OLD
from test_discord_company_source import client as discord_client, job as discord_job, board as discord_board
from test_playstation_company_source import client as playstation_client, job as playstation_job, board as playstation_board
from test_akunacapital_company_source import client as akuna_client, job as akuna_job, board as akuna_board
from test_vercel_company_source import client as vercel_client, job as vercel_job, board as vercel_board
from test_reddit_company_source import client as reddit_client, job as reddit_job, board as reddit_board
from test_humana_company_source import client as humana_client, job as humana_job, graduate as humana_graduate
from test_tmobile_company_source import client as tmobile_client, job as tmobile_job
from test_cursor_company_source import client as cursor_client, job as cursor_job, board as cursor_board
from test_verizon_company_source import client as verizon_client, job as verizon_job, graduate as verizon_graduate, clone as verizon_clone
from test_skydio_company_source import client as skydio_client, job as skydio_job, board as skydio_board
from test_palantir_company_source import client as palantir_client, job as palantir_job, GRAD as PALANTIR_GRAD
from test_coleengineering_company_source import client as cole_client, job as cole_job
from test_att_company_source import client as att_client, job as att_job
from test_boeing_company_source import client as boeing_client, job as boeing_job
from test_optiver_company_source import client as optiver_client, job as optiver_job, board as optiver_board
from test_amazon_company_source import client as amazon_client, job as amazon_job, clone as amazon_clone
from test_publix_company_source import client as publix_client, job as publix_job
from test_shopify_company_source import client as shopify_client, job as shopify_job
from test_morganstanley_company_source import client as morganstanley_client, job as morganstanley_job, clone as morganstanley_clone
from test_deshaw_company_source import client as deshaw_client, job as deshaw_job
from test_cisco_company_source import client as cisco_client, job as cisco_job, intern as cisco_intern, clone as cisco_clone
from test_visa_company_source import client as visa_client, job as visa_job, intern as visa_intern, clone as visa_clone
from test_janestreet_company_source import client as janestreet_client, job as janestreet_job
from test_abbott_company_source import client as abbott_client, job as abbott_job
from test_anduril_company_source import client as anduril_client, job as anduril_job, board as anduril_board
from test_robinhood_company_source import client as robinhood_client, payload as robinhood_payload
from test_epic_company_source import client as epic_client, trades_client as epic_trades_client
from test_leidos_company_source import client as leidos_client, record as leidos_record
from test_apple_company_source import client as apple_client, details as apple_details
from test_amd_company_source import client as amd_client, job as amd_job
from test_doordash_company_source import client as doordash_client, job as doordash_job, board as doordash_board
from test_walmart_company_source import client as walmart_client, job as walmart_job, clone as walmart_clone
from test_boozallen_company_source import client as boozallen_client, job as boozallen_job, clone as boozallen_clone
from test_f5_company_source import client as f5_client, job as f5_job, clone as f5_clone
from test_axiomspace_company_source import client as axiomspace_client, job as axiomspace_job, clone as axiomspace_clone
from test_blueorigin_company_source import client as blueorigin_client, job as blueorigin_job, clone as blueorigin_clone
from test_ebay_company_source import client as ebay_client, student as ebay_student
from test_stripe_company_source import client as stripe_client, job as stripe_job, board as stripe_board
from test_datadog_company_source import client as datadog_client, job as datadog_job, board as datadog_board
from test_coinbase_company_source import client as coinbase_client, job as coinbase_job, board as coinbase_board
from test_voloridge_company_source import client as voloridge_client, job as voloridge_job, board as voloridge_board
from test_xai_company_source import client as xai_client, job as xai_job, board as xai_board
from test_spacex_company_source import client as spacex_client, job as spacex_job, board as spacex_board
from test_riot_company_source import client as riot_client, job as riot_job, board as riot_board
from test_google_company_source import client as google_client, job as google_job, payload as google_payload
from test_dropbox_company_source import client as dropbox_client, job as dropbox_job, board as dropbox_board
from test_docusign_company_source import client as docusign_client, job as docusign_job, graduate as docusign_graduate, clone as docusign_clone, page as docusign_page
from test_twilio_company_source import client as twilio_client, job as twilio_job
from test_micron_company_source import client as micron_client, job as micron_job
from test_uber_company_source import client as uber_client, job as uber_job, intern as uber_intern
from test_waymo_company_source import client as waymo_client, job as waymo_job, graduate as waymo_graduate
from test_added_company_sources import (
    adobe_client, adobe_job, capital_client, capital_detail, capital_row, notion_client,
    load as added_load,
)
from test_feed_publisher_mvp import FakeChannel, FakeClient, direct_posts


@pytest.mark.asyncio
@pytest.mark.parametrize('source_key', ['microsoft', 'ea', 'redhat', 'zoox', 'wellsfargo', 'vanguard', 'fidelity', 'dell', 'cloudflare', 'airbnb', 'epicgames', 'chewy', 'arm', 'qualcomm', 'intel', 'citi', 'jpmorgan', 'mastercard', 'affirm', 'chime', 'adyen', 'block', 'brex', 'plaid', 'astrolab', 'mercury', 'rivian', 'proctergamble', 'linkedin', 'salesforce', 'atlassian', 'zipline', 'vercel', 'ziprecruiter', 'snowflake', 'rippling', 'whatnot', 'drw', 'akunacapital', 'spotify', 'playstation', 'humana', 'discord', 'reddit', 'att', 'tmobile', 'verizon', 'cursor', 'skydio', 'palantir', 'datadog', 'coleengineering', 'boeing', 'walmart', 'optiver', 'publix', 'amazon', 'cisco', 'morganstanley', 'shopify', 'deshaw', 'visa', 'anduril', 'janestreet', 'abbott', 'robinhood', 'epic', 'epic_trades', 'apple', 'adobe', 'capitalone', 'notion', 'leidos', 'waymo', 'doordash', 'riot', 'spacex', 'xai', 'google', 'dropbox', 'amd', 'uber', 'micron', 'twilio', 'docusign', 'blueorigin', 'boozallen', 'f5', 'axiomspace', 'ebay', 'coinbase', 'stripe', 'voloridge'])
async def test_two_pass_dates_tracks_primary_and_direct_copies(config_factory, source_key, monkeypatch):
    config = replace(config_factory(), direct_scraper_intern_channel=333, direct_scraper_new_grad_channel=444)
    today = datetime.now(ZoneInfo(config.schedule_timezone)).replace(hour=12).isoformat()
    yesterday = (datetime.fromisoformat(today) - timedelta(days=1)).isoformat()
    if source_key == 'microsoft':
        from test_microsoft_company_source import job
        from test_pcs_api_company_sources import client
        http = client('microsoft', [job(postedTs=today), job(42, name='Hardware Engineer New Grad', postedTs=today),
                       job(43, postedTs=yesterday)])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'ea':
        from test_ea_company_source import client, job
        # Real-format missing dates publish; a known historical date still suppresses.
        http = client([job(), job(2, title='Hardware Engineer New Grad',
            description='New graduates welcome.', worker='Regular Employee'), job(3, posted=yesterday)])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'zoox':
        from test_zoox_company_source import client, job, GRAD, OLD
        http = client([job(createdAt=int(datetime.fromisoformat(today).timestamp()*1000)), job(GRAD,text='Hardware Engineer New Grad',createdAt=int(datetime.fromisoformat(today).timestamp()*1000)), job(OLD,createdAt=int(datetime.fromisoformat(yesterday).timestamp()*1000))])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'qualcomm':
        from test_qualcomm_company_source import client, job
        http = client([job(postedTs=int(datetime.fromisoformat(today).timestamp())), job(2,name='Hardware Engineer New Grad',
            jobDescription='New graduates welcome.',postedTs=int(datetime.fromisoformat(today).timestamp())),
            job(3,postedTs=int(datetime.fromisoformat(yesterday).timestamp()))])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key in {'intel','chewy','fidelity','vanguard','wellsfargo','redhat'}:
        from test_added_workday_sources import client, job
        http = client(source_key,[job(source_key,startDate=today[:10]), job(source_key,2,title='Hardware Engineer New Grad',
            jobDescription='New graduates welcome.',startDate=today[:10]), job(source_key,3,startDate=yesterday[:10])])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key in {'citi','arm'}:
        from test_added_talentbrew_sources import client, job
        http = client(source_key,[job(source_key,datePosted=today), job(source_key,2,title='Hardware Engineer New Grad',
            description='New graduates welcome.',datePosted=today), job(source_key,3,datePosted=yesterday)])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key in {'jpmorgan','dell'}:
        if source_key == 'dell':
            from test_dell_company_source import client, job
        else:
            from test_jpmorgan_company_source import client, job
        http = client([job(date=today), job(2, title='Hardware Engineer New Grad',
            description='New graduates welcome.', date=today), job(3,date=yesterday)])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'mastercard':
        from test_mastercard_company_source import client, job
        http = client([job(postedDateTrack=[today]), job(2, title='Hardware Engineer New Grad',
            description='New graduates welcome.', postedDateTrack=[today]), job(3, postedDateTrack=[yesterday])])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key in {'brex', 'block', 'adyen', 'chime', 'affirm', 'epicgames', 'airbnb', 'cloudflare'}:
        from test_added_greenhouse_sources import client, job, board
        http = client(board(job(source_key,first_published=today),
            job(source_key,2,title='Hardware Engineer New Grad',content='New graduates welcome.',first_published=today),
            job(source_key,3,first_published=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'plaid':
        from test_plaid_company_source import client, job, board
        http = client(board(job(publishedAt=today), job(2, title='Hardware Engineer New Grad',
            employmentType='FullTime', descriptionPlain='New graduates welcome.', publishedAt=today),
            job(3, publishedAt=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'astrolab':
        from test_astrolab_company_source import client, job, detail
        rows = [job(), job('42', title='Hardware Engineer New Grad', employment_type='full_time',
                description='New graduates welcome.', skills_knowledge_expertise='No professional experience required.'),
                job('43')]
        http = client(rows, {r['id']:detail(r, yesterday if r['id']=='43' else today) for r in rows})
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'mercury':
        from test_mercury_company_source import client, job, board
        http = client(board(job(first_published=today),
            job(42, title='Hardware Engineer New Grad', first_published=today),
            job(43, title='Data Science Intern', first_published=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'proctergamble':
        from test_proctergamble_company_source import client, job, graduate
        http = client([job(postedDate=today), graduate(postedDate=today),
                       job('R999993', title='Hardware Engineer Intern', postedDate=yesterday)])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'linkedin':
        from test_linkedin_company_source import client, job
        http = client([job(posted=today), job(42, title='Hardware Engineer New Grad', posted=today),
                       job(43, posted=yesterday)])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'atlassian':
        from test_atlassian_company_source import client, job, details
        data = details()
        rows = [job(), job('25813', title='Hardware Engineer, 2027 Graduate U.S.'), job('26270')]
        data['25813']['title'] = rows[1]['fields']['title']
        for key in ('26266', '25813', '26270'):
            data[key]['datePosted'] = yesterday if key == '26270' else today
        http = client(rows, data)
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'salesforce':
        from test_salesforce_company_source import client, board, job, GRAD
        http = client(board(job(External_Job_Posting_Start_Date=today[:10]),
            job(GRAD, Job_Posting_Title='Hardware Engineer New Grad', External_Job_Posting_Start_Date=today[:10]),
            job('JR999', External_Job_Posting_Start_Date=yesterday[:10])))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'rippling':
        from job_bot.company_sources.companies.rippling import RipplingSource
        old_id = '00000000-0000-4000-8000-000000000043'
        original = RipplingSource.to_observation
        # Known historical observation is synthetic; live createdOn stays ignored.
        def dated(self, row, detail):
            observation = original(self, row, detail)
            return replace(observation, posted_date=yesterday) if row['id'] == old_id else observation
        monkeypatch.setattr(RipplingSource, 'to_observation', dated)
        http = rippling_client([rippling_job(),
            rippling_job(RIPPLING_GRAD, name='Hardware Engineer New Grad'),
            rippling_job(old_id, name='Software Engineer Intern')])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'zipline':
        http = zipline_client(zipline_board(
            zipline_job(first_published=today),
            zipline_job(42, title='Hardware Engineer New Grad', first_published=today),
            zipline_job(43, first_published=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'ziprecruiter':
        # Real internship and synthetic hardware/graduate/history variants.
        http = ziprecruiter_client(ziprecruiter_board(
            ziprecruiter_job(first_published=today),
            ziprecruiter_job(42, title='Hardware Engineer New Grad', first_published=today),
            ziprecruiter_job(43, first_published=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'snowflake':
        # Real graduate plus synthetic internship/hardware/history variants.
        http = snowflake_client(snowflake_board(
            snowflake_job(publishedAt=today),
            snowflake_job(SNOW_INTERN, title='Hardware Engineer Intern', employmentType='Intern', publishedAt=today),
            snowflake_job(SNOW_OLD, title='Data Science Intern', employmentType='Intern', publishedAt=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'whatnot':
        # Live internship/graduate; hardware, third ID and delivery dates are synthetic.
        http = whatnot_client([whatnot_job(datePosted=today[:10]),
            whatnot_job(WHATNOT_GRAD, title='Hardware Engineer New Grad', datePosted=today[:10]),
            whatnot_job(WHATNOT_OLD, title='Data Science Intern', datePosted=yesterday[:10])])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'drw':
        # Real tracks, synthetic hardware/history and publication dates.
        http = drw_client(drw_board(drw_job(first_published=today),
            drw_job(7980165, title='Hardware Engineer', first_published=today),
            drw_job(43, title='Data Science Intern', first_published=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'akunacapital':
        # Real tracks, synthetic historical identity and publication dates.
        http = akuna_client(akuna_board(akuna_job(first_published=today),
            akuna_job(8013085, first_published=today), akuna_job(43, first_published=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'spotify':
        # Both tracks, hardware and delivery dates are synthetic.
        timestamp = lambda value: int(datetime.fromisoformat(value).timestamp() * 1000)
        http = spotify_client([spotify_job(createdAt=timestamp(today)),
            spotify_job(SPOTIFY_GRAD, text='Hardware Engineer New Grad', createdAt=timestamp(today)),
            spotify_job(SPOTIFY_OLD, text='Data Science Intern', createdAt=timestamp(yesterday))])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'playstation':
        # Live internship, synthetic graduate/hardware and delivery dates.
        http = playstation_client(playstation_board(playstation_job(first_published=today),
            playstation_job(42, title='Hardware Engineer New Grad', first_published=today),
            playstation_job(43, title='Data Science Intern', first_published=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'humana':
        # Real internship plus synthetic graduate/hardware and delivery dates.
        http = humana_client([humana_job(postedDate=today), humana_graduate(postedDate=today),
            humana_job('R-999993', title='Hardware Engineer Intern', postedDate=yesterday)])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'discord':
        # No live early-career positives: both tracks/hardware/dates are synthetic.
        http = discord_client(discord_board(discord_job(first_published=today),
            discord_job(42, title='Hardware Engineer New Grad', first_published=today),
            discord_job(43, title='Data Science Intern', first_published=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'vercel':
        # Real internship shape; graduate/hardware and delivery dates are synthetic.
        http = vercel_client(vercel_board(vercel_job(first_published=today),
            vercel_job(42, title='Hardware Engineer New Grad', first_published=today),
            vercel_job(43, title='Data Science Intern', first_published=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'reddit':
        # Both tracks, hardware and delivery dates are synthetic.
        http = reddit_client(reddit_board(reddit_job(first_published=today),
            reddit_job(42, title='Hardware Engineer New Grad', first_published=today),
            reddit_job(43, title='Data Science Intern', first_published=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'att':
        # Live internship/graduate identities; historical hardware and dates are synthetic.
        http = att_client([att_job(datePosted=today[:10]),
            att_job('100954809408', datePosted=today[:10]),
            att_job('100954809888', title='Hardware Engineer Intern', datePosted=yesterday[:10])])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'tmobile':
        # Real internship, synthetic graduate/hardware and delivery dates.
        http = tmobile_client([tmobile_job(1, posted=today),
            tmobile_job(2, title='Software Engineer New Grad', description='New graduates welcome.', posted=today),
            tmobile_job(3, title='Hardware Engineer Intern', posted=yesterday)])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'verizon':
        # Real internship; graduate, hardware identity and delivery dates are synthetic.
        http = verizon_client([verizon_job(startDate=today[:10]),
            verizon_graduate(startDate=today[:10]),
            verizon_clone(43, title='Hardware Engineer Intern', startDate=yesterday[:10])])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'cursor':
        # Real graduate; synthetic internship/hardware variants and delivery dates.
        http = cursor_client(cursor_board(cursor_job(publishedAt=today),
            cursor_job('36e69353-0452-4bf6-9f35-b1e7307959a7', title='Software Engineer Intern',
                       employmentType='Intern', descriptionPlain='Currently enrolled in CS.', publishedAt=today),
            cursor_job('8b795459-4f93-45b2-a570-bed630cb09ee', title='Hardware Engineer Intern',
                       employmentType='Intern', descriptionPlain='Currently enrolled in EE.', publishedAt=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'palantir':
        # Real internship/graduate/design identities, synthetic delivery dates.
        timestamp = lambda value: int(datetime.fromisoformat(value).timestamp() * 1000)
        http = palantir_client([palantir_job(createdAt=timestamp(today)),
            palantir_job(PALANTIR_GRAD, createdAt=timestamp(today)),
            palantir_job('1a935143-e857-480c-bc5a-ad625d754eb6', createdAt=timestamp(yesterday))])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'skydio':
        # Real SWE, hardware graduate and hardware intern; only dates are synthetic.
        http = skydio_client(skydio_board(skydio_job(publishedAt=today),
            skydio_job('ba62805c-ebe7-4b99-85af-f58c807b4dd1', publishedAt=today),
            skydio_job('36d75e36-eeb2-4399-8887-37c4a5ff5800', publishedAt=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'coleengineering':
        # Graduate/hardware and dates are synthetic; live AI internship is historical.
        date = lambda value: datetime.fromisoformat(value).strftime('%m/%d/%Y %I:%M %p')
        http = cole_client([cole_job(posted=date(today)),
            cole_job(2, title='Hardware Engineer New Grad', posted=date(today)),
            cole_job(3, title='Data Science Intern', posted=date(yesterday))])
        expected, suppressed, interns, grads = 3, 0, 2, 1
    elif source_key == 'boeing':
        # Real SWE internship and FPGA graduate; only delivery dates change.
        http = boeing_client([boeing_job(datePosted=today[:10]),
            boeing_job('101919452784', datePosted=today[:10]),
            boeing_job('100364523056', datePosted=yesterday[:10])])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'optiver':
        # Real internship/graduate identities; only dates are synthetic.
        http = optiver_client(optiver_board(optiver_job(first_published=today),
            optiver_job(8402079002, first_published=today), optiver_job(8402114002, first_published=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'publix':
        # Both tracks and current/historical dates are synthetic; live inventory is ineligible.
        date = lambda value: datetime.fromisoformat(value).strftime('%b %d, %Y')
        http = publix_client([publix_job(posted=date(today)),
            publix_job(2, title='Hardware Engineer New Grad', posted=date(today)),
            publix_job(3, posted=date(yesterday))])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'amazon':
        # Both live tracks; only dates/third identity are synthetic.
        date = lambda value: datetime.fromisoformat(value).strftime('%B %d, %Y')
        http = amazon_client([amazon_job(posted_date=date(today)),
            amazon_job('10581943', posted_date=date(today)), amazon_clone(43, posted_date=date(yesterday))])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'morganstanley':
        from job_bot.company_sources.companies.morganstanley import MorganStanleySource
        # Real tracks remain undated. Only the old identity/date are synthetic.
        intern, grad, old = morganstanley_job(), morganstanley_job('20906'), morganstanley_clone(43)
        # This publishing test controls dates; keep live fixture deadlines from expiring.
        for row in (intern, grad, old):
            row['applicationDate'] = 'Jan 01, 2099'
        original = MorganStanleySource.to_observation
        monkeypatch.setattr(MorganStanleySource, 'to_observation', lambda self, row, detail:
            replace(original(self, row, detail), posted_date=yesterday)
            if row['jobNumber'] == '43' else original(self, row, detail))
        http = morganstanley_client([intern, grad, old])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'shopify':
        http = shopify_client([shopify_job(publishedDate=today[:10]),
            shopify_job(2, title='Hardware Engineer New Grad', employmentType='FullTime', publishedDate=today[:10]),
            shopify_job(3, publishedDate=yesterday[:10])], roles=True)
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'deshaw':
        from job_bot.company_sources.companies.deshaw import DEShawSource
        intern, grad, old = deshaw_job(), deshaw_job(2646), deshaw_job(5893)
        # Live roles are undated; only the historical observation date is synthetic.
        original = DEShawSource.to_observation
        monkeypatch.setattr(DEShawSource, 'to_observation', lambda self, row, group:
            replace(original(self, row, group), posted_date=yesterday)
            if row['id'] == old['id'] else original(self, row, group))
        http = deshaw_client([intern, grad, old])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'cisco':
        # Real graduate plus synthetic current internship and historical dates.
        current = datetime.fromisoformat(today).strftime('%Y-%m-%dT%H:%M:%S.000%z')
        historical = datetime.fromisoformat(yesterday).strftime('%Y-%m-%dT%H:%M:%S.000%z')
        http = cisco_client([cisco_intern(postedDate=current), cisco_job(postedDate=current),
                             cisco_clone('9000043', postedDate=historical)])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'visa':
        # Live graduate; internship, historical identity and dates are synthetic.
        http = visa_client([visa_intern(startDate=today[:10]),
            visa_job(startDate=today[:10]), visa_clone(43, startDate=yesterday[:10])])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'janestreet':
        from job_bot.company_sources.companies.janestreet import JaneStreetSource
        intern, grad, old = janestreet_job(), janestreet_job(8594541002), janestreet_job(8624440002)
        # Both live tracks remain undated. Only the historical observation date
        # is synthetic, to prove the shared no-backfill policy independently.
        original = JaneStreetSource.to_observation
        monkeypatch.setattr(JaneStreetSource, 'to_observation', lambda self, row:
            replace(original(self, row), posted_date=yesterday) if row['id'] == old['id'] else original(self, row))
        http = janestreet_client([intern, grad, old])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'anduril':
        # Both live tracks; only publication dates change for delivery boundaries.
        intern = anduril_job(first_published=today)
        grad = anduril_job(5162263007, first_published=today)
        old = anduril_job(5148101007, first_published=yesterday)
        http = anduril_client(anduril_board(intern, grad, old))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'abbott':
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
    elif source_key == 'rivian':
        from test_rivian_company_source import client, job, graduate, clone, page
        intern, grad = job(posted_date=today), graduate(posted_date=today)
        old = clone(43, posted_date=yesterday)
        http = client(pages={1: page([intern, intern, grad], 0), 2: page([grad, old], 99999)})
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'docusign':
        # Real intern; synthetic graduate, historical identity and controlled dates.
        intern, grad = docusign_job(posted_date=today), docusign_graduate(posted_date=today)
        old = docusign_clone(43, posted_date=yesterday)
        http = docusign_client(pages={1: docusign_page([intern, intern, grad], 136),
                                    2: docusign_page([grad, old], 137)})
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'twilio':
        # Both positive tracks are synthetic; current live roles require experience.
        intern = twilio_job(efcustomTextPostDate=[today[:10]])
        grad = twilio_job(id=42, name='Software Engineer New Grad', efcustomTextPostDate=[today[:10]])
        old = twilio_job(id=43, efcustomTextPostDate=[yesterday[:10]])
        http = twilio_client([intern, grad, old])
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
    elif source_key == 'walmart':
        intern = walmart_job(startDate=today[:10])
        grad = walmart_job('R-2630120', startDate=today[:10])
        old = walmart_clone(43, startDate=yesterday[:10])
        http = walmart_client([intern, grad, old])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'boozallen':
        # Live intern and graduate; only dates and historical identity are synthetic.
        http = boozallen_client([boozallen_job(startDate=today[:10]),
            boozallen_job('R0251336', startDate=today[:10]),
            boozallen_clone(43, startDate=yesterday[:10])])
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'f5':
        # Live internship; public graduate, dates and historical identity are synthetic.
        intern = f5_job(startDate=today[:10])
        grad = f5_clone(42, title='Hardware Engineer New Grad', startDate=today[:10],
                        jobDescription='Bachelor degree in electrical engineering. New graduates welcome.')
        old = f5_clone(43, startDate=yesterday[:10])
        http = f5_client([intern, grad, old])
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
    elif source_key == 'stripe':
        # Real internship and graduate; only dates are synthetic.
        http = stripe_client(stripe_board(stripe_job(first_published=today),
            stripe_job(8128744, first_published=today), stripe_job(8194291, first_published=yesterday)))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'datadog':
        # Live internship; graduate, historical identity and dates are synthetic.
        intern = datadog_job(first_published=today)
        grad = datadog_job(id=42, title='Software Engineer New Grad', first_published=today,
            metadata=[{'name': 'Early Career Time Type', 'value': 'Early Career'}],
            content='Build software. New graduates welcome.',
            absolute_url='https://careers.datadoghq.com/detail/42/?gh_jid=42')
        old = datadog_job(id=43, first_published=yesterday,
            absolute_url='https://careers.datadoghq.com/detail/43/?gh_jid=43')
        http = datadog_client(datadog_board(intern, grad, old))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'coinbase':
        # Real internship; graduate, older identity and controlled dates are synthetic.
        intern = coinbase_job(first_published=today)
        grad = coinbase_job(id=42, title='Software Engineer New Grad', first_published=today,
            content='New graduates welcome. 0-2 years of professional experience.',
            absolute_url='https://www.coinbase.com/careers/positions/42?gh_jid=42')
        old = coinbase_job(id=43, first_published=yesterday,
            absolute_url='https://www.coinbase.com/careers/positions/43?gh_jid=43')
        http = coinbase_client(coinbase_board(intern, grad, old))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'voloridge':
        # Both live tracks; only dates change for the delivery boundaries.
        intern = voloridge_job(first_published=today)
        grad = voloridge_job(4419326009, first_published=today)
        old = voloridge_job(4226247009, first_published=yesterday)
        http = voloridge_client(voloridge_board(intern, grad, old))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'xai':
        # Actual internship and graduate roles; only dates and old ID are synthetic.
        intern = xai_job(first_published=today)
        grad = xai_job(5152408007, first_published=today)
        old = xai_job(id=43, first_published=yesterday,
            absolute_url='https://job-boards.greenhouse.io/xai/jobs/43')
        http = xai_client(xai_board(intern, grad, old))
        expected, suppressed, interns, grads = 3, 1, 1, 1
    elif source_key == 'spacex':
        # Real internship and new-grad posts; dates and third identity are synthetic.
        intern = spacex_job(first_published=today)
        grad = spacex_job(8696097002, first_published=today)
        old = spacex_job(id=43, first_published=yesterday,
            absolute_url='https://boards.greenhouse.io/spacex/jobs/43')
        http = spacex_client(spacex_board(intern, grad, old))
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
        # Moving API totals and repeated IDs must still yield one observation
        # per job and preserve two-pass publishing/deduplication behavior.
        http = google_client([intern, grad, old], pages=[
            google_payload([intern, intern, grad], 135), google_payload([grad, old], 133)])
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
        assert source_key in {'epic', 'epic_trades'}, source_key
        http = epic_trades_client() if source_key == 'epic_trades' else epic_client()
        source_key = 'epic'  # Real undated internships follow shared No time policy.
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
        from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
        cached = getattr(COMPANY_SOURCE_REGISTRY[source_key], 'supports_detail_inventory', False)
        assert second.duplicates == (0 if cached or source_key in {'ea','atlassian','tmobile','coleengineering','epic','boeing'} else expected)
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
            if source_key in {'ea', 'rippling', 'deshaw', 'morganstanley', 'coleengineering'}:
                assert all(any('No time' in field.value for field in embed.fields)
                           for embed in channels[primary].sent)
            if source_key in {'ea', 'redhat', 'zoox', 'wellsfargo', 'vanguard', 'fidelity', 'dell', 'cloudflare', 'airbnb', 'epicgames', 'chewy', 'arm', 'qualcomm', 'intel', 'citi', 'jpmorgan', 'mastercard', 'affirm', 'chime', 'adyen', 'block', 'brex', 'plaid', 'astrolab', 'mercury', 'proctergamble', 'rivian', 'salesforce', 'atlassian', 'vercel', 'zipline', 'ziprecruiter', 'snowflake', 'rippling', 'whatnot', 'drw', 'akunacapital', 'playstation', 'spotify', 'reddit', 'discord', 'tmobile', 'palantir', 'datadog', 'coleengineering', 'boeing', 'walmart', 'optiver', 'amazon', 'cisco', 'morganstanley', 'shopify', 'deshaw', 'visa', 'janestreet', 'anduril', 'waymo', 'doordash', 'riot', 'xai', 'dropbox', 'amd', 'uber', 'micron', 'twilio', 'docusign', 'blueorigin', 'boozallen', 'f5', 'axiomspace', 'ebay', 'coinbase', 'stripe', 'voloridge'}:
                all_jobs = [embed for thread in channels[mirror].extra_threads for embed in thread.sent]
                assert {e.footer.text: e.to_dict() for e in all_jobs} == {
                    e.footer.text: e.to_dict() for e in channels[primary].sent}
                assert len(all_jobs) == len(channels[primary].sent)
        assert await publisher.publish_pending() == (0, 0)
    finally:
        await database.close()
