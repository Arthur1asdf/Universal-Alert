"""New provider integrations retain quiet per-job 403 recovery and source failures."""
import importlib
import logging
import pytest
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_company_blocked_details import BlockOneDetail, refusal

SOURCES=['intel', 'chewy', 'fidelity', 'vanguard', 'wellsfargo', 'citi', 'arm', 'dell', 'jpmorgan', 'mastercard', 'qualcomm']

def fixture_client(key):
    if key in {'intel','chewy','fidelity','vanguard','wellsfargo','redhat'}:
        from test_added_workday_sources import client,job
        return client(key,[job(key),job(key,2)])
    if key in {'citi','arm'}:
        from test_added_talentbrew_sources import client,job
        return client(key,[job(key),job(key,2)])
    module=importlib.import_module('test_'+key+'_company_source')
    return module.client([module.job(),module.job(2)])

@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.asyncio
async def test_detail_refusal_continues_and_next_poll_recovers(key,caplog):
    caplog.set_level(logging.INFO)
    source=create_company_source(key,fixture_client(key));fault=BlockOneDetail(source)
    result=await source.fetch()
    assert fault.blocked==1 and fault.calls==2
    assert len(result.observations)==1 and result.rejected==1
    assert 'single-job-skipped-remaining-jobs-continue' in caplog.text
    assert 'next-scheduled-poll' in caplog.text and 'private-token' not in caplog.text
    assert not any(r.levelno>=logging.ERROR for r in caplog.records)
    assert len((await create_company_source(key,fixture_client(key)).fetch()).observations)==2

@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('status',[401,429,503])
@pytest.mark.asyncio
async def test_other_detail_failures_stop_before_snapshot(key,status):
    source=create_company_source(key,fixture_client(key))
    error=RateLimitError('https://jobs.example/',7200) if status==429 else refusal(status)
    BlockOneDetail(source,error=error)
    with pytest.raises(type(error)):await source.fetch()
