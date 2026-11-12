"""Capital One HTML-card API discovery, termination and operator diagnostics."""
import json

import pytest
from bs4 import BeautifulSoup

from job_bot.company_sources.companies.capitalone import CapitalOneSource
from job_bot.company_sources.public_json import PublicInventoryError
from test_added_company_sources import AdobeResponse, capital_client, capital_detail, capital_row
from test_stripe_company_source import operator_output


def with_navigation(data):
    soup = BeautifulSoup(data['results'], 'html.parser')
    controls = BeautifulSoup('<div class="pagination-paging"><a class="prev disabled" '
        'href="/search-jobs/resultspost&p=1">Previous</a><a class="next" '
        'href="/search-jobs/resultspost&p=2">Next</a></div>', 'html.parser')
    soup.select_one('#search-results-list').append(controls)
    return {'results': str(soup)}


@pytest.mark.asyncio
async def test_full_page_navigation_is_not_inventory_and_empty_page_terminates():
    records = [(capital_row(capital_detail(title='Accountant'), str(101041287500 + i)), {})
               for i in range(99)] + [(capital_row(), capital_detail())]
    # Each synthetic card retains its own valid identity, including non-candidates.
    for row, _ in records[:-1]:
        row['url'] = row['url'].rsplit('/', 1)[0] + '/' + row['id']
    http = capital_client(records)
    original = http.request.side_effect

    async def request(method, url, **kwargs):
        reply = await original(method, url, **kwargs)
        return AdobeResponse(with_navigation(json.loads(await reply.text()))) if method == 'POST' else reply

    http.request.side_effect = request
    result = await CapitalOneSource(http).fetch()
    assert [o.external_id for o in result.observations] == ['101041287424']
    assert result.pages_checked == 7  # A full and empty page per scope, then one detail.
    assert [c.kwargs['json']['CurrentPage'] for c in http.request.await_args_list
            if c.args[0] == 'POST'] == [1, 2] * 3


@pytest.mark.asyncio
async def test_navigation_exclusion_keeps_malformed_job_rows_and_real_page_limits(config_factory):
    http = capital_client()
    data, _, _ = await http.post_json(CapitalOneSource.api_url, json=CapitalOneSource.body(None, 1))
    data = with_navigation(data)
    data['results'] = data['results'].replace('data-job-id="101041287424"', '')
    rows, _ = CapitalOneSource.read_page(data, None, 1)
    assert len(rows) == 1 and not rows[0]['id']
    soup = BeautifulSoup(data['results'], 'html.parser')
    listing = soup.select_one('#search-results-list')
    for _ in range(100):
        listing.append(BeautifulSoup('<a href="/job/malformed"><h2>Intern</h2></a>', 'html.parser'))
    http.request.side_effect = None
    # Match the first scope's echoed filters while keeping 101 genuine card rows.
    html = str(soup).replace('</div><div id="search-results-list">',
        '<button data-id="Internship" data-field-name="industry"></button></div><div id="search-results-list">')
    http.request.return_value = AdobeResponse({'results': html})
    with pytest.raises(PublicInventoryError) as caught:
        await CapitalOneSource(http).fetch()
    output = await operator_output(config_factory(), caught.value)
    assert 'rows=101' in output['attachment'] and '<= 100 rows' in output['attachment']
    assert 'no partial' in output['attachment'] and output['mention']


@pytest.mark.asyncio
async def test_short_and_duplicate_only_pages_continue_until_empty():
    first = capital_detail()
    second = capital_detail(title='Hardware Engineer Intern',
        url=first['url'].rsplit('/', 1)[0] + '/101041287425')
    rows = [(capital_row(first), first), (capital_row(second, '101041287425'), second)]
    http = capital_client(rows)
    original = http.request.side_effect
    async def request(method, url, **kwargs):
        if method == 'POST':
            body = dict(kwargs['json'])
            page = body['CurrentPage']
            # Two short duplicate pages must not hide a later new job.
            record = rows[0 if page < 3 else 1]
            reply = await capital_client([record] if page < 4 else []).post_json(
                url, json={**body, 'CurrentPage': 1})
            data = reply[0]
            data['results'] = data['results'].replace('data-current-page="1"', f'data-current-page="{page}"')
            return AdobeResponse(data)
        return await original(method, url, **kwargs)
    http.request.side_effect = request
    result = await CapitalOneSource(http).fetch()
    assert {o.external_id for o in result.observations} == {'101041287424', '101041287425'}
    assert result.pages_checked == 14  # Four pages per facet, two deduplicated details.
    assert all(not c.args[1].endswith('.xml') for c in http.request.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['json', 'envelope', 'filters', 'page', 'detail', 'conflict', 'page_cap', 'detail_cap'])
async def test_failures_reach_operator_with_measured_context(failure, config_factory):
    http = capital_client()
    original = http.request.side_effect
    async def request(method, url, **kwargs):
        reply = await original(method, url, **kwargs)
        body = await reply.text()
        if method == 'POST':
            if failure == 'json': body = 'private-token'
            elif failure == 'envelope': body = json.dumps({'results': '<html>private-token</html>'})
            elif failure == 'filters': body = body.replace('6252001', 'private-token')
            elif failure == 'page': body = body.replace('data-current-page=\\"1', 'data-current-page=\\"9')
        elif failure == 'detail': body = '<script type="application/ld+json">private-token</script>'
        elif failure == 'conflict': body = body.replace('Applied Research', 'AI Research')
        return AdobeResponse(body=body)
    http.request.side_effect = request
    source = CapitalOneSource(http)
    if failure == 'page_cap': source.max_pages = 0
    if failure == 'detail_cap': source.max_details = 0
    with pytest.raises(PublicInventoryError) as caught:
        await source.fetch()
    output = await operator_output(config_factory(), caught.value)
    for token in ('company_api_capitalone', 'Expected:', 'Received:', 'Impact:', 'Next:',
                  'no partial', 'max_pages', 'max_details', 'body_chars', 'request_elapsed_seconds',
                  'source_elapsed_seconds', 'https://www.capitalonecareers.com/'):
        assert token in output['attachment']
    assert output['mention'] and 'private-token' not in str(output)
