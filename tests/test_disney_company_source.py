"""Selected Disney live tracks/controls; hardware, dates and failure variants are synthetic."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.disney import DisneySource, DisneyResponseError, US
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/disney_jobs.json').read_text())


def job(identifier='10163753', **changes):
    d = payload()['details'][identifier]
    d.update(changes)
    return d


def clone(identifier='90000001', **changes):
    d = job(**changes)
    old = d['jobId']
    d.update(jobId=identifier, reqId=identifier, jobSeqNo='TWNTWDUS'+identifier+'EXTERNALENGLOBAL')
    if d.get('applyUrl'):
        d['applyUrl'] = d['applyUrl'].replace(old, identifier)
    return d


def row(d):
    return {k:d[k] for k in ('jobId','reqId','title','country','location','postedDate')}


def client(records=None, *, mutate=None, failure=None):
    f=payload() if records is None else {'search':[row(d) for d in records], 'details':{d['jobId']:d for d in records}}
    async def request(method,url,**kwargs):
        if failure:raise failure
        body=kwargs['json'];key=body['ddoKey']
        if key=='refineSearch':
            rows=f['search'][body['from']:body['from']+body['size']]
            result={key:{'status':200,'totalHits':len(f['search']),'hits':len(rows),'data':{'jobs':deepcopy(rows)}}}
        else:
            result={key:{'status':200,'hits':1,'totalHits':1,'data':{'job':deepcopy(f['details'][body['jobId']])}}}
        result=mutate(body,result) if mutate else result
        status,text,mime=result if isinstance(result,tuple) else (200,json.dumps(result),'application/json')
        r=SimpleNamespace(status=status,headers={'Content-Type':mime,'Retry-After':'7200','Set-Cookie':'private-token'},text=AsyncMock(return_value=text))
        class Response:
            async def __aenter__(self):return r
            async def __aexit__(self,*args):pass
            def __getattr__(self,key):return getattr(r,key)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request),_timeout_seconds=30)


@pytest.mark.asyncio
async def test_real_tracks_fields_and_scope():
    http = client()
    result = await DisneySource(http).fetch()
    assert {(o.external_id, o.track) for o in result.observations} == {
        ('10163753', 'internship'), ('10158631', 'internship'), ('10162487', 'internship'),
        ('10159981', 'internship'), ('10162134', 'new_grad')}
    assert result.rejected == 6
    assert DisneySource.search_body(0)['selected_fields'] == {'country': [US]}
    assert http.request.await_args_list[1].kwargs['json']['from'] == 11
    assert result.pages_checked == 12  # two list pages + ten candidate details
    grad = next(o for o in result.observations if o.track == 'new_grad')
    assert grad.application_url == 'https://join.disneycareers.com/global/en/job/10162134'
    assert grad.posted_date == '2026-10-21T20:47:19.000+0000'
    assert grad.source_ref == 'disney/10162134' and grad.company == 'Disney'
    assert 'supervisoryEmail' not in json.dumps([o.raw_data for o in result.observations])
    assert (await DisneySource(client()).fetch()).content_sha == result.content_sha
    for call in http.request.await_args_list:
        assert call.args == ('POST', DisneySource.api_url)
        assert call.kwargs['read_body'] and call.kwargs['defer_rate_limits']


  # Level I alone is insufficient.


async def assert_operator(config,error,*expected):
    sent=await operator_output(config,error)
    for text in ('Expected:', 'Received:', 'Unknown', 'no partial', 'next scheduled poll',
                 'status', 'body_chars', 'request_elapsed_seconds', 'source_elapsed_seconds',
                 'timeout_total_seconds', 'request_attempts', *expected):
        assert text in sent['attachment']
    assert 'no partial' in sent['embed']
    assert 'private-token' not in sent['attachment']+sent['embed']
