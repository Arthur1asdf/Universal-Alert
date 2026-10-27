"""Explicit Discord-only thumbnail repair; dry-run by default, no bot gateway/DB."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import re

import discord

from job_bot.company_logo_cards import company_logo_tile, thumbnail_matches
from job_bot.config import load_config

MARKER = re.compile(r'(?:^| • )jobbot:[a-f0-9]{20}(?: • |$)')
DIRECT_CODE = re.compile(r'(?:^|[ ,•])DS-1(?:$|[ ,•])')


def replacements(message, bot_id: int, *, direct_destination: bool):
    """Copy embeds, changing only thumbnails of positively identified DS jobs."""
    if message.author.id != bot_id:
        return [], []
    embeds = [discord.Embed.from_dict(embed.to_dict()) for embed in message.embeds]
    changes = []
    for index, embed in enumerate(embeds):
        footer = embed.footer.text or ''
        if not MARKER.search(footer) or not (direct_destination or DIRECT_CODE.search(footer)):
            continue
        companies = [field.value for field in embed.fields if field.name == 'Company']
        if len(companies) != 1:
            changes.append({'index': index, 'company': None, 'status': 'unmatched'})
            continue
        company = companies[0]
        logo = company_logo_tile(company)
        if not logo:
            changes.append({'index': index, 'company': company, 'status': 'unmatched'})
        elif thumbnail_matches(embed, logo, getattr(message, 'attachments', []),
                               channel_id=getattr(getattr(message, 'channel', None), 'id', None)):
            changes.append({'index': index, 'company': company, 'status': 'current'})
        else:
            changes.append({'index': index, 'company': company, 'status': 'change',
                            'before': embed.thumbnail.url, 'after': logo.url})
            embed.set_thumbnail(url=logo.url)
    return embeds, changes


async def discover_channels(client, config):
    direct = {config.direct_scraper_intern_channel, config.direct_scraper_new_grad_channel} - {None}
    parents = direct | {config.discord_channel_id, config.discord_new_grad_channel_id,
                        config.consolidated_internship_channel_id, config.consolidated_new_grad_channel_id}
    channels = {}
    active = {}
    for channel_id in sorted(parents - {None, 0}):
        channel = await client.fetch_channel(channel_id)
        channels[channel.id] = (channel, channel.id in direct)
        # Primary delivery destinations may be All Jobs threads. Their selected
        # consolidated parent is traversed separately; threads have no children.
        if isinstance(channel, discord.Thread):
            continue
        if channel.guild.id not in active:
            active[channel.guild.id] = await channel.guild.active_threads()
        for thread in active[channel.guild.id]:
            if thread.parent_id == channel.id:
                channels[thread.id] = (thread, channel.id in direct)
        async for thread in channel.archived_threads(limit=None):
            channels[thread.id] = (thread, channel.id in direct)
    return channels


def audit_write(audit, record):
    if audit:
        audit.write(json.dumps(record) + '\n')
        audit.flush()
        os.fsync(audit.fileno())


async def repair_channel(channel, *, client, direct, apply, audit, counts, companies):
    archived = isinstance(channel, discord.Thread) and channel.archived
    reopened = False
    try:
        async for message in channel.history(limit=None, oldest_first=True):
            counts['messages_scanned'] += 1
            _, changes = replacements(message, client.user.id, direct_destination=direct)
            for change in changes:
                counts[change['status']] += 1
                if change['status'] == 'unmatched':
                    print(json.dumps({'unmatched': change['company'], 'channel': channel.id, 'message': message.id}), flush=True)
            if not any(change['status'] == 'change' for change in changes):
                continue
            counts['cards_needing_update'] += 1
            companies.update(change['company'] for change in changes if change['status'] == 'change')
            if not apply:
                continue
            # Re-read immediately before editing, preserving intervening changes.
            current = await channel.fetch_message(message.id)
            embeds, fresh_changes = replacements(current, client.user.id, direct_destination=direct)
            if not any(change['status'] == 'change' for change in fresh_changes):
                continue
            if archived and not reopened:
                await channel.edit(archived=False, reason='Requested company logo repair')
                reopened = True
            audit_write(audit, {'stage': 'before', 'channel': channel.id, 'message': current.id,
                                'embeds': [embed.to_dict() for embed in current.embeds], 'changes': fresh_changes,
                                'attachment_ids': [item.id for item in getattr(current, 'attachments', [])]})
            tiles = {change['after']: company_logo_tile(change['company']) for change in fresh_changes
                     if change['status'] == 'change'}
            files = [tile.file() for tile in tiles.values()]
            try:
                await current.edit(embeds=embeds,
                                   attachments=[*getattr(current, 'attachments', []), *files],
                                   allowed_mentions=discord.AllowedMentions.none())
            finally:
                for file in files:
                    file.close()
            verified = await channel.fetch_message(current.id)
            for change in fresh_changes:
                if change['status'] == 'change' and not thumbnail_matches(
                    verified.embeds[change['index']], tiles[change['after']], getattr(verified, 'attachments', []),
                    channel_id=channel.id,
                ):
                    raise RuntimeError(f'Logo verification failed channel={channel.id} message={current.id}; stop and inspect audit before retry')
            counts['cards_updated'] += 1
            audit_write(audit, {'stage': 'verified', 'channel': channel.id, 'message': current.id})
    finally:
        if reopened:
            await channel.edit(archived=True, reason='Restore archived state after company logo repair')


async def run(args):
    os.environ['BOT_ENV'] = args.environment
    config = load_config()
    if not config.discord_token:
        raise RuntimeError('Selected environment has no configured Discord token')
    counts, companies = Counter(), Counter()
    audit = args.audit.open('x', encoding='utf-8') if args.apply else None
    try:
        async with discord.Client(intents=discord.Intents.none()) as client:
            await client.login(config.discord_token)
            channels = await discover_channels(client, config)
            print(json.dumps({'environment': args.environment, 'apply': args.apply, 'channels': len(channels)}), flush=True)
            await repair_channels(channels, client=client, apply=args.apply,
                                  audit=audit, counts=counts, companies=companies)
    finally:
        if audit:
            audit.close()
    print(json.dumps({'environment': args.environment, 'counts': dict(counts), 'companies': dict(companies)}), flush=True)
    return 1 if counts['unmatched'] else 0


async def repair_channels(channels, **kwargs):
    # Channels are independent; Discord's client still enforces API rate limits.
    semaphore = asyncio.Semaphore(3)
    async def bounded(channel, direct):
        async with semaphore:
            for attempt in range(3):
                try:
                    await repair_channel(channel, direct=direct, **kwargs)
                    break
                except discord.HTTPException as exc:
                    retry = exc.status in {500, 502, 503, 504} and attempt < 2
                    delay = 5 * (attempt + 1)
                    print(json.dumps({
                        'source': 'discord_logo_repair', 'operation': 'repair_channel',
                        'channel': channel.id, 'expected': 'readable history and verified thumbnail edits',
                        'http_status': exc.status, 'discord_code': exc.code,
                        'impact': 'earlier edits may be saved; audit retained; cause unknown',
                        'next': f'rescan channel after {delay}s; skip correct logos' if retry else 'stop; inspect audit before resuming',
                    }), flush=True)
                    if not retry:
                        raise
                    await asyncio.sleep(delay)
            print(json.dumps({'channel': channel.id, 'counts': dict(kwargs['counts'])}), flush=True)
    tasks = [asyncio.create_task(bounded(channel, direct)) for channel, direct in channels.values()]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        # Await restoration of archived threads before closing the HTTP client.
        await asyncio.gather(*tasks, return_exceptions=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--environment', choices=('prod', 'dev'), required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--audit', type=Path, help='New JSONL file for original embeds and verified edits')
    args = parser.parse_args()
    if args.apply and not args.audit:
        parser.error('--apply requires --audit pointing to a new file')
    try:
        return asyncio.run(run(args))
    except discord.HTTPException as exc:
        print(f'Discord logo repair failed: HTTP {exc.status}, code {exc.code}; operation stopped. Review audit and rerun dry-run before retrying.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
