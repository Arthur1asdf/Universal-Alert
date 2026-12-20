"""Publish reviewed X hiring, outreach and learning bulletins without a gateway."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import asyncio
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit

import discord
from dotenv import load_dotenv

from job_bot.environment import environment_value

PRODUCTION_CHANNEL = 1560829343595233352
TIMEOUT_SECONDS = 120
MAX_ITEMS = 20
LOCK_PATH = Path(__file__).resolve().parents[1] / "x_digest.lock"


@dataclass(frozen=True)
class Bulletin:
    card: discord.Embed
    url: str
    marker: str


def make_card(item: dict) -> Bulletin:
    kind = item.get('kind')
    if kind not in {'hiring', 'outreach', 'follow', 'resource', 'recap'}:
        raise ValueError('kind must be hiring, outreach, follow, resource or recap')
    parsed = urlsplit(item.get('url', ''))
    profile = kind in {'follow', 'outreach'}
    pattern = r'/([A-Za-z0-9_]{1,15})' if profile else r'/([A-Za-z0-9_]{1,15})/status/([0-9]+)'
    match = re.fullmatch(pattern, parsed.path.rstrip('/'))
    if parsed.scheme != 'https' or parsed.netloc not in {'x.com', 'twitter.com'} or not match:
        raise ValueError('A public HTTPS X post/profile URL is required')
    identity = match[1].lower() if profile else match[2]
    if kind == 'outreach' and identity in {
        'home', 'explore', 'search', 'notifications', 'messages', 'settings',
        'i', 'intent', 'compose', 'login', 'logout', 'signup', 'tos', 'privacy',
    }:
        raise ValueError('An outreach contact requires a public X account profile')
    url = 'https://x.com/' + identity if kind == 'outreach' else 'https://x.com' + parsed.path.rstrip('/')
    if kind == 'follow' and item.get('follow_confirmed') is not True:
        raise ValueError('A follow requires visible confirmation on X')
    reason = item.get('reason', '')
    limit = 600 if kind == 'recap' else 240
    if (not isinstance(reason, str) or not 1 <= len(reason.strip()) <= limit
            or '\n' in reason or re.search(r'https?://', reason)):
        raise ValueError(f'reason must be 1–{limit} characters, without links or newlines')
    label = {'hiring': 'Why apply', 'outreach': 'Why contact', 'follow': 'Why followed',
             'resource': 'Why useful', 'recap': 'Today in tech'}[kind]
    card = discord.Embed(title=label, description=reason.strip(), colour=0x5865F2)
    return Bulletin(card, url, f'x-digest:v1:{kind}:{identity}')


def card_matches(message, card):
    return len(message.embeds) == 1 and message.embeds[0].to_dict() == card.to_dict()


async def publish(channel, bot_id: int, cards: list[Bulletin], *, apply: bool, counts: dict,
                  refresh_existing: bool = False):
    # Finish history before any mutation; only our own non-webhook messages count.
    history = []
    async for message in channel.history(limit=None, oldest_first=True):
        counts['history_messages'] += 1
        if message.author.id == bot_id and not message.webhook_id:
            history.append(message)
    processed = set()
    for bulletin in cards:
        if bulletin.marker in processed:
            counts['duplicates'] += 1
            continue
        processed.add(bulletin.marker)
        link = next((m for m in history if m.content == bulletin.url), None)
        existing = None
        if link is not None:
            if link.reference:  # Recognize earlier card-first pairs without replaying them.
                existing = next((m for m in history if m.id == link.reference.message_id), None)
            else:
                position = history.index(link)
                if position + 1 < len(history) and card_matches(history[position + 1], bulletin.card):
                    existing = history[position + 1]
        if existing is None and link is None:
            existing = next((m for m in history if any(
                embed.footer.text == bulletin.marker for embed in m.embeds)), None)
        if existing is not None and refresh_existing and not card_matches(existing, bulletin.card):
            counts['would_edit'] = counts.get('would_edit', 0) + 1
            if apply:
                await existing.edit(embed=bulletin.card, allowed_mentions=discord.AllowedMentions.none())
                existing = await channel.fetch_message(existing.id)
                if existing.author.id != bot_id or existing.webhook_id or not card_matches(existing, bulletin.card):
                    raise RuntimeError('Edited card did not match expected content and author')
                counts['edited'] = counts.get('edited', 0) + 1
        if existing is not None and link is not None:
            counts['duplicates'] += 1
            continue
        if link is None:
            counts['would_link'] = counts.get('would_link', 0) + 1
            if apply:
                counts['send_calls'] += 1
                sent = await channel.send(content=bulletin.url, allowed_mentions=discord.AllowedMentions.none())
                link = await channel.fetch_message(sent.id)
                if (link.author.id != bot_id or link.webhook_id or link.content != bulletin.url
                        or link.reference):
                    raise RuntimeError('Link receipt did not match expected URL and author')
                history.append(link)
        # Two ordinary messages: native X preview first, then the short explanation.
        # No reply references, which create an extra quoted-message header in Discord.
        if existing is None:
            counts['would_send'] += 1
            if apply:
                counts['send_calls'] += 1
                sent = await channel.send(embed=bulletin.card, allowed_mentions=discord.AllowedMentions.none())
                existing = await channel.fetch_message(sent.id)
                if (existing.author.id != bot_id or existing.webhook_id or existing.reference
                        or not card_matches(existing, bulletin.card)):
                    raise RuntimeError('Card receipt did not match expected content and author')
                history.append(existing)
        if apply:
            counts['confirmed'] += 1
            print(json.dumps({'card_id': existing.id, 'message_id': link.id,
                              'url': link.jump_url, 'marker': bulletin.marker}), flush=True)


def failure_report(error, args, counts, started, operation):
    return {
        'source': 'x_digest', 'environment': args.environment, 'channel_id': args.channel_id,
        'operation': operation, 'observed': type(error).__name__,
        'expected': 'complete history reconciliation and verified separate URL followed by compact explanation card delivery',
        'elapsed_seconds': round(time.monotonic() - started, 3),
        'deadline_seconds': TIMEOUT_SECONDS, 'counts': counts,
        'http_status': getattr(error, 'status', 'unavailable'),
        'discord_code': getattr(error, 'code', 'unavailable'),
        'cause': 'unknown beyond error type and status; raw exception/body withheld',
        'request_timing_and_sdk_attempts': 'unavailable; discord.py owns HTTP retries/rate-limit waits',
        'impact': 'earlier confirmed cards, edits and links remain; an unconfirmed send may have reached Discord',
        'next': 'stopped without application retry; fix access/input then rerun the SAME batch to reconcile history before sending',
    }


async def run(args):
    started = time.monotonic()
    counts = dict(history_messages=0, duplicates=0, would_send=0, send_calls=0, confirmed=0)
    operation = 'validate_input'
    try:
        if args.environment != 'prod' and args.channel_id == PRODUCTION_CHANNEL:
            raise ValueError('Development may not target the production X channel')
        if args.environment == 'prod' and args.channel_id != PRODUCTION_CHANNEL:
            raise ValueError('Production X delivery is restricted to the requested channel')
        payload = json.loads(args.input.read_text())
        if not isinstance(payload, list) or not 1 <= len(payload) <= MAX_ITEMS:
            raise ValueError('A batch must be a list of 1–20 reviewed items')
        cards = [make_card(item) for item in payload]
        load_dotenv('.env', override=False)
        os.environ['BOT_ENV'] = args.environment
        token = environment_value('DISCORD_TOKEN')
        if not token:
            raise ValueError('Selected environment has no Discord credential')
        # Same-checkout executions cannot race between history and sending.
        operation = 'acquire_execution_lock'
        with LOCK_PATH.open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            async with asyncio.timeout(TIMEOUT_SECONDS):
                async with discord.Client(intents=discord.Intents.none()) as client:
                    operation = 'login'
                    await client.login(token)
                    operation = 'fetch_channel'
                    channel = await client.fetch_channel(args.channel_id)
                    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                        raise ValueError('Destination must support text messages and history')
                    operation = 'reconcile_and_publish'
                    await publish(channel, client.user.id, cards, apply=args.apply, counts=counts,
                                  refresh_existing=args.refresh_existing)
        print(json.dumps({'complete': counts, 'apply': args.apply, 'channel_id': args.channel_id,
                          'elapsed_seconds': round(time.monotonic() - started, 3)}))
        return 0
    except Exception as error:
        print(json.dumps(failure_report(error, args, counts, started, operation)), file=sys.stderr)
        return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--environment', choices=('prod', 'dev'), required=True)
    parser.add_argument('--channel-id', type=int, required=True)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--refresh-existing', action='store_true', help='Shorten matching earlier cards in place')
    parser.add_argument('--apply', action='store_true', help='Send; default only reconciles and previews counts')
    return asyncio.run(run(parser.parse_args()))


if __name__ == '__main__':
    raise SystemExit(main())
