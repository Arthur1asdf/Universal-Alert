"""Attach bundled white company-logo tiles; no image downloads or runtime rendering."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
import hashlib
from io import BytesIO
from pathlib import Path
import re
from urllib.parse import urlsplit

import discord

from job_bot.company_sources.logos import COMPANY_LOGOS, company_logo_for_sources

ASSET_ROOT = Path(__file__).parent / 'company_sources/logo_assets'
JOB_MARKER = re.compile(r'(?:^| • )jobbot:[a-f0-9]{20}(?: • |$)')
DIRECT_CODE = re.compile(r'(?:^|[ ,•])DS-\d+(?:$|[ ,•])')


@dataclass(frozen=True)
class LogoTile:
    filename: str
    data: bytes

    @property
    def url(self):
        return f'attachment://{self.filename}'

    def file(self):
        return discord.File(BytesIO(self.data), filename=self.filename)


@lru_cache(maxsize=64)
def company_logo_tile(company: str) -> LogoTile | None:
    url = company_logo_for_sources(company, ['direct_card'])
    if not url:
        return None
    source_id = next(key for key, logo in COMPANY_LOGOS.items() if logo.url == url)
    key = source_id.removeprefix('company_api_')
    data = (ASSET_ROOT / f'{key}.png').read_bytes()
    digest = hashlib.sha256(data).hexdigest()[:12]
    return LogoTile(f'ds-logo-{key}-{digest}.png', data)


def tile_for_embed(embed, *, direct_destination=False):
    footer = embed.footer.text or ''
    if not JOB_MARKER.search(footer) or not (direct_destination or DIRECT_CODE.search(footer)):
        return None
    companies = [field.value for field in embed.fields if field.name == 'Company']
    return company_logo_tile(companies[0]) if len(companies) == 1 else None


def thumbnail_matches(embed, tile, attachments, *, channel_id=None):
    """Recognize versioned uploads, including Discord's hidden embed attachments."""
    url = embed.thumbnail.url or ''
    if any(item.filename == tile.filename and (
        url == tile.url or (urlsplit(url).hostname in {'cdn.discordapp.com', 'media.discordapp.net'}
                           and urlsplit(url).path == urlsplit(item.url).path)
    ) for item in attachments):
        return True
    # Discord can omit embed-only files from Message.attachments. Require the
    # official CDN, this channel, content-versioned filename and tile dimensions.
    parsed = urlsplit(url)
    parts = parsed.path.strip('/').split('/')
    return bool(channel_id and parsed.hostname in {'cdn.discordapp.com', 'media.discordapp.net'}
                and len(parts) == 4 and parts[:2] == ['attachments', str(channel_id)]
                and parts[2].isdigit() and parts[3] == tile.filename
                and embed.thumbnail.width == 256 and embed.thumbnail.height == 256)


@contextmanager
def logo_attachments(embeds, *, direct_destination=False):
    """Apply local thumbnails and keep upload handles alive through the send."""
    tiles = {}
    for embed in embeds:
        tile = tile_for_embed(embed, direct_destination=direct_destination)
        if tile:
            embed.set_thumbnail(url=tile.url)
            tiles[tile.filename] = tile
    files = [tile.file() for tile in tiles.values()]
    try:
        yield ({'file': files[0]} if len(files) == 1 else {'files': files}) if files else {}
    finally:
        for file in files:
            file.close()
