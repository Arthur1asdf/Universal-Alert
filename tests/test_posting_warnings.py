import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from job_bot.posting_warnings import LocalPostingWarnings, warning_reason
from job_bot.utils.posting_identity import PostingEvidence
from test_feed_publisher_mvp import FakeChannel


def job_embed(number, *, company='Example', url=None, warning=False):
    embed = discord.Embed(title='Software Engineer Intern', url=url or f'https://example.com/jobs/{10000+number}')
    embed.add_field(name='Company', value=company)
    embed.add_field(name='Location', value='Austin, TX')
    embed.set_footer(text=f'Job Bot • jobbot:{number:020x} • DS-1')
    if warning:
        embed.add_field(name='⚠️ Similar posting',
                        value='Same company, title and location; different application links. '
                              '[View previous posting](https://discord.com/channels/123/111/456).')
    return embed


@pytest.mark.parametrize('changes, text', [
    ({}, 'Same application link'),
    ({'url': 'https://example.com/details/12345'}, 'Same requisition; different application links'),
    ({'url': 'https://example.com/jobs/67890'}, 'Same company, title and location; different application links'),
    ({'company': 'Other'}, 'company names differ'),
    ({'company': '', 'url': 'https://example.com/jobs/67890'}, 'Same title and location'),
    ({'locations': ['Boston, MA']}, 'Same application link; locations differ'),
    ({'title': 'Data Engineer Intern'}, 'Same application link; titles differ'),
    ({'title': 'Data Engineer Intern', 'locations': ['Boston, MA'], 'company': 'Other'},
     'Same application link; company names, titles and locations differ'),
    ({'locations': ['Boston, MA'], 'url': 'https://example.com/details/12345'}, 'Same requisition; locations differ'),
    ({'locations': ['Austin, US']}, 'Same application link; matching job details'),
    ({'locations': ['Boston, MA'], 'url': 'https://example.com/jobs/67890'}, None),
    ({'company': 'Other', 'url': 'https://example.com/jobs/67890'}, None),
])
def test_warning_explains_actual_matching_evidence(changes, text):
    fields = dict(company='Example', title='Software Engineer Intern', locations=['Austin, TX'],
                  url='https://example.com/jobs/12345')
    reason = warning_reason(PostingEvidence.build(**fields), PostingEvidence.build(**{**fields, **changes}))
    assert text in reason if text else reason is None


@pytest.mark.asyncio
async def test_copy_uses_earliest_local_bot_post_without_mutating_original():
    destination = FakeChannel([], channel_id=333)
    other = await destination.send(embed=job_embed(1))
    other.author.id = 999
    previous = await destination.send(embed=job_embed(2))
    await destination.send(embed=job_embed(3))
    incoming = job_embed(4, warning=True)
    before = str(incoming.to_dict())
    localizer = LocalPostingWarnings()
    localized = await localizer.localize(incoming, destination, 42)
    assert f'/123/333/{previous.id}' in localized.fields[-1].value
    assert '/111/' not in localized.fields[-1].value
    assert str(incoming.to_dict()) == before
    assert destination.history_kwargs == {'limit': None, 'oldest_first': True}
    restarted = await LocalPostingWarnings().localize(incoming, destination, 42)
    assert restarted.to_dict() == localized.to_dict()


@pytest.mark.asyncio
@pytest.mark.parametrize('unavailable', [False, True])
async def test_no_local_receipt_never_falls_back_to_another_channel(unavailable):
    destination = FakeChannel([], channel_id=333)
    if unavailable:
        def history(**kwargs):
            raise asyncio.TimeoutError()
        destination.history = history
    embed = await LocalPostingWarnings().localize(job_embed(1, warning=True), destination, 42)
    assert 'different application links' in embed.fields[-1].value
    assert 'unavailable in this channel/thread' in embed.fields[-1].value
    assert 'discord.com' not in embed.fields[-1].value


@pytest.mark.asyncio
async def test_deleted_local_receipt_is_skipped():
    destination = FakeChannel([], channel_id=333)
    await destination.send(embed=job_embed(1))
    previous = await destination.send(embed=job_embed(2))
    destination.fetch_message = AsyncMock(side_effect=[
        discord.NotFound(SimpleNamespace(status=404, reason='Not Found'), 'missing'), previous,
    ])
    embed = await LocalPostingWarnings().localize(job_embed(3, warning=True), destination, 42)
    assert f'/333/{previous.id}' in embed.fields[-1].value


@pytest.mark.asyncio
async def test_conflicting_metadata_warning_links_to_local_post_after_restart():
    destination = FakeChannel([], channel_id=333)
    previous = await destination.send(embed=job_embed(1))
    incoming = job_embed(2, url=previous.embeds[0].url, warning=True)
    incoming.title = 'Data Engineer Intern'
    localized = await LocalPostingWarnings().localize(incoming, destination, 42)
    assert 'Same application link; titles differ.' in localized.fields[-1].value
    assert f'/123/333/{previous.id}' in localized.fields[-1].value
    assert '/111/' not in localized.fields[-1].value


@pytest.mark.asyncio
@pytest.mark.parametrize('codes', ['DS-1, GH-1', 'DS-1, JB-13', 'DS-1, DS-2', 'DS-1, DSJ-17', 'DS-11'])
async def test_generated_direct_warning_excludes_aggregator_history(codes):
    destination = FakeChannel([], channel_id=333)
    aggregator = job_embed(1)
    aggregator.set_footer(text=f'Job Bot • jobbot:{1:020x} • {codes}')
    await destination.send(embed=aggregator)
    direct = await destination.send(embed=job_embed(2))
    localized = await LocalPostingWarnings().localize(job_embed(3), destination, 42, generate=True)
    assert f'/123/333/{direct.id}' in localized.fields[-1].value
