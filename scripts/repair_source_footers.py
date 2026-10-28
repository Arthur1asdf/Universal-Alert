"""Migrate historical job footer codes via Discord REST; dry-run by default."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time

import discord

from job_bot.config import load_config
from scripts.repair_direct_logos import MARKER, audit_write, discover_channels

LEGACY_CODES = {**{f'GH-{number}': f'DS-{number + 1}' for number in range(1, 11)}, 'JB-13': 'DSJ-17'}
CODE = re.compile(r'\b(?:GH|JB)-\d+\b')


def authored_embed(embed):
    """Ignore only Discord's regenerated media dimensions and preview metadata."""
    data = deepcopy(embed.to_dict())
    for key in ('thumbnail', 'image'):
        media = data.get(key, {})
        for generated in ('width', 'height', 'content_type', 'placeholder', 'placeholder_version'):
            media.pop(generated, None)
    return data


def edit_matches(verified, current, embeds):
    """Require exact authored embeds, message text and attachment preservation."""
    return ([authored_embed(embed) for embed in verified.embeds] == [authored_embed(embed) for embed in embeds]
            and verified.content == current.content
            and [item.id for item in verified.attachments] == [item.id for item in current.attachments])


def replacements(message):
    """Preserve every embed field except recognized source tokens in job footers."""
    embeds, changes = [], []
    for index, embed in enumerate(message.embeds):
        data = deepcopy(embed.to_dict())
        footer = embed.footer.text or ''
        if MARKER.search(footer):
            unknown = set(CODE.findall(footer)) - LEGACY_CODES.keys()
            if unknown:
                raise ValueError('Unknown legacy source code: ' + ','.join(sorted(unknown)))
            after = CODE.sub(lambda match: LEGACY_CODES[match[0]], footer)
            if after != footer:
                data['footer']['text'] = after
                changes.append({'index': index, 'before': footer, 'after': after})
        embeds.append(discord.Embed.from_dict(data))
    return embeds, changes


async def repair_channel(channel, *, client, before, apply, audit, counts):
    archived = isinstance(channel, discord.Thread) and channel.archived
    reopened = False
    try:
        async for message in channel.history(limit=None, oldest_first=True, before=before):
            counts['messages_scanned'] += 1
            if not message.author.bot:
                continue
            _, changes = replacements(message)
            if not changes:
                continue
            if message.author.id != client.user.id or getattr(message, 'webhook_id', None):
                counts[f'other_author_{message.author.id}'] += 1
                continue
            counts['cards_needing_update'] += 1
            audit_write(audit, {'stage': 'candidate', 'channel': channel.id,
                                'message': message.id, 'changes': changes})
            if not apply:
                continue
            current = await channel.fetch_message(message.id)
            if current.author.id != client.user.id or getattr(current, 'webhook_id', None):
                raise RuntimeError('Message ownership changed before edit')
            embeds, changes = replacements(current)
            if not changes:
                counts['already_updated'] += 1
                continue
            if archived and not reopened:
                await channel.edit(archived=False, reason='Requested historical source-code update')
                reopened = True
            audit_write(audit, {'stage': 'before', 'channel': channel.id, 'message': current.id,
                                'embeds': [embed.to_dict() for embed in current.embeds],
                                'attachment_ids': [item.id for item in current.attachments], 'changes': changes})
            # Omitting content and attachments preserves them; disable mentions on edits.
            verified = await current.edit(embeds=embeds, allowed_mentions=discord.AllowedMentions.none())
            if not edit_matches(verified, current, embeds):
                # Read persisted state before failing; never relax authored fields.
                counts['verification_refetches'] += 1
                verified = await channel.fetch_message(current.id)
            if not edit_matches(verified, current, embeds):
                audit_write(audit, {'stage': 'verification_mismatch', 'channel': channel.id,
                    'message': current.id, 'expected_embeds': [e.to_dict() for e in embeds],
                    'received_embeds': [e.to_dict() for e in verified.embeds],
                    'content_matches': verified.content == current.content,
                    'attachments_match': [a.id for a in verified.attachments] == [a.id for a in current.attachments]})
                raise RuntimeError(f'Edit verification failed channel={channel.id} message={current.id}')
            counts['cards_updated'] += 1
            audit_write(audit, {'stage': 'verified', 'channel': channel.id, 'message': current.id})
    finally:
        if reopened:
            await channel.edit(archived=True, reason='Restore archive after source-code update')


async def repair_channels(channels, **kwargs):
    semaphore = asyncio.Semaphore(6)
    async def bounded(channel):
        async with semaphore:
            await repair_channel(channel, **kwargs)
            kwargs['counts']['channels_completed'] += 1
            print(json.dumps({'channel_complete': channel.id, 'counts': dict(kwargs['counts'])}), flush=True)
    tasks = [asyncio.create_task(bounded(channel)) for channel, _ in channels.values()]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def run(args):
    os.environ['BOT_ENV'] = args.environment
    config = load_config()
    if not config.discord_token:
        raise RuntimeError('Selected environment has no Discord credential')
    counts = Counter()
    started = time.monotonic()
    before = datetime.fromisoformat(args.before) if args.before else datetime.now(timezone.utc)
    if before.tzinfo is None:
        raise ValueError('--before requires an explicit timezone')
    # Exclusive creation prevents overwriting an earlier backup or audit.
    fd = os.open(args.audit, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as audit:
        async with discord.Client(intents=discord.Intents.none()) as client:
            await client.login(config.discord_token)
            channels = await discover_channels(client, config)
            print(json.dumps({'environment': args.environment, 'apply': args.apply,
                              'before': before.isoformat(), 'bot_id': client.user.id,
                              'channels': len(channels), 'audit': str(args.audit)}), flush=True)
            async def progress():
                while True:
                    await asyncio.sleep(30)
                    print(json.dumps({'progress': dict(counts), 'elapsed_seconds': round(time.monotonic()-started, 1)}), flush=True)
            heartbeat = asyncio.create_task(progress())
            try:
                await repair_channels(channels, client=client, before=before, apply=args.apply,
                                      audit=audit, counts=counts)
            except Exception as error:
                print(json.dumps({'operation': 'historical source-footer repair',
                    'error_type': type(error).__name__, 'http_status': getattr(error, 'status', 'unavailable'),
                    'discord_code': getattr(error, 'code', 'unavailable'), 'counts': dict(counts),
                    'elapsed_seconds': round(time.monotonic()-started, 1),
                    'expected': 'all selected job footer edits verified; other message fields unchanged',
                    'impact': 'earlier verified edits remain saved; original embeds retained in audit',
                    'next': 'stopped; inspect audit and rerun dry-run before resuming',
                    'cause': 'unknown beyond error type/status; exception text withheld'}), flush=True)
                raise
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
    print(json.dumps({'complete': dict(counts), 'before': before.isoformat(),
                      'elapsed_seconds': round(time.monotonic()-started, 1)}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--environment', choices=('prod', 'dev'), required=True)
    parser.add_argument('--before', help='Exclusive ISO timestamp cutoff; reuse the dry-run cutoff when applying')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--audit', type=Path, required=True, help='New private JSONL audit path')
    args = parser.parse_args()
    try:
        asyncio.run(run(args))
    except Exception as error:
        print(json.dumps({'stopped': type(error).__name__, 'next': 'inspect audit; no automatic retry'}), flush=True)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
