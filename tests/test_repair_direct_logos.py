"""Historical logo repair preserves messages and excludes unrelated cards."""
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from job_bot.company_logo_cards import company_logo_tile
from scripts.repair_direct_logos import replacements, repair_channel, discover_channels


@pytest.mark.asyncio
async def test_discovery_accepts_all_jobs_primary_threads_and_deduplicates_parent_scan(config_factory):
    config = config_factory()
    config.discord_channel_id = 444
    config.discord_new_grad_channel_id = None
    config.consolidated_internship_channel_id = 333
    primary = MagicMock(spec=discord.Thread)
    primary.id, primary.parent_id = 444, 333
    sibling = SimpleNamespace(id=555, parent_id=333)
    async def archived(**kwargs):
        yield sibling
    parent = SimpleNamespace(id=333, archived_threads=archived,
        guild=SimpleNamespace(id=123, active_threads=AsyncMock(return_value=[primary])))
    client = SimpleNamespace(fetch_channel=AsyncMock(side_effect=lambda cid: {333: parent, 444: primary}[cid]))
    channels = await discover_channels(client, config)
    assert set(channels) == {333, 444, 555}
    assert channels[444] == (primary, False)
    parent.guild.active_threads.assert_awaited_once()


def message(*, author=1, footer='Job Bot • jobbot:0123456789abcdef0123 • DS-1', company='Dropbox'):
    embed = discord.Embed(title='Engineer', description='Original apply link', url='https://example.com/job')
    embed.add_field(name='Company', value=company)
    embed.add_field(name='Warning', value='Keep this warning')
    embed.set_footer(text=footer)
    embed.set_thumbnail(url='https://example.com/old.png')
    return SimpleNamespace(id=99, author=SimpleNamespace(id=author), embeds=[embed], content='Keep text', edit=AsyncMock())


def test_changes_only_thumbnail_and_never_mutates_original():
    original = message()
    before = original.embeds[0].to_dict()
    embeds, changes = replacements(original, 1, direct_destination=False)
    expected = {**before, 'thumbnail': {'url': company_logo_tile('Dropbox').url}}
    assert embeds[0].to_dict() == expected
    assert original.embeds[0].to_dict() == before
    assert changes[0]['status'] == 'change'
    original.embeds = embeds
    tile = company_logo_tile('Dropbox')
    original.attachments = [SimpleNamespace(filename=tile.filename, url='https://cdn.discordapp.com/attachments/1/2/' + tile.filename)]
    assert replacements(original, 1, direct_destination=False)[1][0]['status'] == 'current'


@pytest.mark.parametrize('kwargs,direct', [
    ({'author': 2}, True), ({'footer': 'Category menu'}, True),
    ({'footer': 'Job Bot • jobbot:digest:0123456789abcdef0123 • DS-1'}, True),
    ({'footer': 'Job Bot • jobbot:0123456789abcdef0123 • JB-13'}, False),
    ({'footer': 'Job Bot • jobbot:0123456789abcdef0123 • DSJ-17'}, False),
    ({'footer': 'Job Bot • jobbot:0123456789abcdef0123 • DS-2'}, False),
    ({'footer': 'Job Bot • jobbot:0123456789abcdef0123 • DS-11'}, False),
])
def test_excludes_other_authors_menus_digests_and_aggregator_cards(kwargs, direct):
    assert replacements(message(**kwargs), 1, direct_destination=direct)[1] == []


def test_legacy_direct_destination_without_source_code_and_unknown_employer():
    assert replacements(message(footer='Job Bot • jobbot:0123456789abcdef0123'), 1, direct_destination=True)[1][0]['status'] == 'change'
    assert replacements(message(company='Dropbox Partner'), 1, direct_destination=True)[1][0]['status'] == 'unmatched'


@pytest.mark.asyncio
@pytest.mark.parametrize('apply', [False, True])
async def test_dry_run_and_apply_verify_edits_and_keep_fresh_fields(apply):
    old, fresh = message(), message()
    fresh.embeds[0].description = 'Updated before repair'
    existing_attachment = SimpleNamespace(id=25, filename='notes.txt', url='https://example.com/notes.txt')
    fresh.attachments = [existing_attachment]
    expected, _ = replacements(fresh, 1, direct_destination=True)
    verified = message()
    verified.embeds = expected
    tile = company_logo_tile('Dropbox')
    verified.attachments = [SimpleNamespace(filename=tile.filename, url='https://cdn.discordapp.com/attachments/1/2/' + tile.filename)]
    async def history(**kwargs):
        yield old
    channel = SimpleNamespace(id=123, history=history, fetch_message=AsyncMock(side_effect=[fresh, verified]))
    counts = Counter()
    await repair_channel(channel, client=SimpleNamespace(user=SimpleNamespace(id=1)), direct=True,
                         apply=apply, audit=None, counts=counts, companies=Counter())
    if apply:
        assert counts['cards_updated'] == 1
        assert fresh.edit.await_args.kwargs['embeds'][0].description == 'Updated before repair'
        assert 'content' not in fresh.edit.await_args.kwargs
        assert fresh.edit.await_args.kwargs['attachments'][0] is existing_attachment
        assert fresh.edit.await_args.kwargs['attachments'][1].filename == tile.filename
        assert channel.fetch_message.await_count == 2
    else:
        fresh.edit.assert_not_awaited()
        channel.fetch_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_archive_restored_and_audit_retained_when_edit_fails(tmp_path):
    from unittest.mock import MagicMock
    import json

    original = message()
    original.edit.side_effect = RuntimeError('simulated edit failure')
    async def history(**kwargs):
        yield original
    channel = MagicMock(spec=discord.Thread)
    channel.id, channel.archived = 123, True
    channel.history = history
    channel.fetch_message = AsyncMock(return_value=original)
    channel.edit = AsyncMock()
    with (tmp_path / 'audit.jsonl').open('w+') as audit:
        with pytest.raises(RuntimeError, match='simulated edit failure'):
            await repair_channel(channel, client=SimpleNamespace(user=SimpleNamespace(id=1)), direct=True,
                                 apply=True, audit=audit, counts=Counter(), companies=Counter())
        audit.seek(0)
        saved = json.loads(audit.read())
        assert saved['stage'] == 'before'
        assert saved['embeds'] == [original.embeds[0].to_dict()]
    assert [call.kwargs['archived'] for call in channel.edit.await_args_list] == [False, True]


@pytest.mark.asyncio
async def test_channel_concurrency_is_bounded_and_failure_cancels_remaining(monkeypatch):
    import asyncio
    from scripts import repair_direct_logos as repair

    active = peak = cleaned = 0
    gate = asyncio.Event()
    async def worker(channel, **kwargs):
        nonlocal active, peak, cleaned
        active += 1
        peak = max(peak, active)
        try:
            if active == 3:
                gate.set()
            await gate.wait()
            if channel.id == 0:
                raise RuntimeError('simulated channel failure')
            await asyncio.Event().wait()
        finally:
            active -= 1
            cleaned += 1
    monkeypatch.setattr(repair, 'repair_channel', worker)
    channels = {i: (SimpleNamespace(id=i), True) for i in range(8)}
    with pytest.raises(RuntimeError, match='simulated channel failure'):
        await asyncio.wait_for(repair.repair_channels(channels, counts=Counter()), timeout=2)
    assert peak == 3
    assert active == 0 and cleaned >= 3


@pytest.mark.asyncio
async def test_transient_discord_errors_rescan_with_bounded_retry_and_safe_context(monkeypatch, capsys):
    from scripts import repair_direct_logos as repair
    failure = discord.HTTPException(SimpleNamespace(status=503, reason='Unavailable'), 'private response body')
    worker = AsyncMock(side_effect=[failure, None])
    monkeypatch.setattr(repair, 'repair_channel', worker)
    sleep = AsyncMock()
    monkeypatch.setattr(repair.asyncio, 'sleep', sleep)
    await repair.repair_channels({1: (SimpleNamespace(id=1), True)}, counts=Counter())
    assert worker.await_count == 2
    sleep.assert_awaited_once_with(5)
    output = capsys.readouterr().out
    assert 'private response body' not in output
    assert '503' in output and 'rescan channel after 5s' in output
    assert 'cause unknown' in output
    worker.side_effect = [failure] * 3
    worker.reset_mock()
    with pytest.raises(discord.HTTPException):
        await repair.repair_channels({1: (SimpleNamespace(id=1), True)}, counts=Counter())
    assert worker.await_count == 3
    assert 'stop; inspect audit before resuming' in capsys.readouterr().out
