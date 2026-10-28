"""Historical footer migration preserves messages, ownership and archive state."""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from scripts.repair_source_footers import replacements, repair_channel, edit_matches
from test_repair_direct_logos import message


def card(footer='Job Bot • jobbot:0123456789abcdef0123 • DS-1, GH-1, GH-10, JB-13'):
    result = message(footer=footer)
    result.author.bot = True
    result.attachments = [SimpleNamespace(id=25)]
    result.webhook_id = None
    result.embeds[0].set_footer(text=footer, icon_url='https://example.com/icon.png')
    return result


def test_only_footer_codes_change_and_second_pass_is_empty():
    original = card()
    before = deepcopy(original.embeds[0].to_dict())
    embeds, changes = replacements(original)
    expected = {**before, 'footer': {**before['footer'], 'text':
        'Job Bot • jobbot:0123456789abcdef0123 • DS-1, DS-2, DS-11, DSJ-17'}}
    assert embeds[0].to_dict() == expected
    assert original.embeds[0].to_dict() == before
    assert len(changes) == 1
    original.embeds = embeds
    assert replacements(original)[1] == []


@pytest.mark.parametrize('footer', ['Category menu • JB-13',
    'Job Bot • jobbot:digest:0123456789abcdef0123 • GH-1',
    'Job Bot • jobbot:0123456789abcdef0123 • DS-1, DS-2, DSJ-17'])
def test_non_job_and_current_footers_are_untouched(footer):
    assert replacements(card(footer))[1] == []


def test_unknown_legacy_code_stops_instead_of_guessing():
    with pytest.raises(ValueError, match='GH-11'):
        replacements(card('Job Bot • jobbot:0123456789abcdef0123 • GH-11'))


def test_generated_thumbnail_metadata_can_change_but_image_url_cannot():
    original = card()
    data = original.embeds[0].to_dict()
    data['thumbnail'] = {'url': 'https://example.com/logo.png', 'width': 100, 'height': 100,
                         'content_type': 'image/png', 'placeholder': 'preview', 'placeholder_version': 1}
    original.embeds = [discord.Embed.from_dict(data)]
    updated = card()
    after = deepcopy(data)
    after['thumbnail'] = {'url': 'https://example.com/logo.png', 'width': 0, 'height': 0}
    updated.embeds = [discord.Embed.from_dict(after)]
    assert edit_matches(updated, original, original.embeds)
    updated.embeds[0].set_thumbnail(url='https://example.com/different.png')
    assert not edit_matches(updated, original, original.embeds)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['dry', 'apply', 'other_author', 'webhook', 'failure', 'verify_failure', 'refetch'])
async def test_repair_safety_and_archive_restoration(mode):
    old, fresh = card(), card()
    fresh.embeds[0].description = 'Content changed since scan'
    if mode == 'other_author':
        old.author.id = 2
    if mode == 'webhook':
        old.webhook_id = 7
    expected, _ = replacements(fresh)
    verified = card()
    verified.embeds = expected
    fresh.edit.return_value = verified
    if mode == 'verify_failure':
        verified.embeds[0].title = 'Unexpected change'
    if mode == 'failure':
        fresh.edit.side_effect = RuntimeError('simulated failure')
    cutoff = datetime.now(timezone.utc)
    async def history(**kwargs):
        assert kwargs == {'limit': None, 'oldest_first': True, 'before': cutoff}
        yield old
    channel = MagicMock(spec=discord.Thread)
    channel.id, channel.archived = 123, True
    channel.history = history
    channel.fetch_message = AsyncMock(return_value=fresh)
    if mode == 'refetch':
        fresh.edit.return_value = card()
        channel.fetch_message.side_effect = [fresh, verified]
    channel.edit = AsyncMock()
    counts = Counter()
    with tempfile.TemporaryFile(mode='w+') as audit:
        call = repair_channel(channel, client=SimpleNamespace(user=SimpleNamespace(id=1)),
                              before=cutoff, apply=mode != 'dry', audit=audit, counts=counts)
        if mode in {'failure', 'verify_failure'}:
            with pytest.raises(RuntimeError):
                await call
        else:
            await call
        audit.seek(0)
        records = [json.loads(line) for line in audit]
    if mode in {'other_author', 'webhook', 'dry'}:
        fresh.edit.assert_not_awaited()
        channel.fetch_message.assert_not_awaited()
        channel.edit.assert_not_awaited()
        assert counts['cards_updated'] == 0
    else:
        kwargs = fresh.edit.await_args.kwargs
        assert kwargs['embeds'][0].description == 'Content changed since scan'
        assert 'content' not in kwargs and 'attachments' not in kwargs
        assert kwargs['allowed_mentions'].to_dict() == discord.AllowedMentions.none().to_dict()
        assert [call.kwargs['archived'] for call in channel.edit.await_args_list] == [False, True]
        assert records[1]['stage'] == 'before'
        assert records[1]['embeds'] == [embed.to_dict() for embed in fresh.embeds]
        assert counts['cards_updated'] == (1 if mode in {'apply', 'refetch'} else 0)
        assert counts['verification_refetches'] == (1 if mode in {'refetch', 'verify_failure'} else 0)
