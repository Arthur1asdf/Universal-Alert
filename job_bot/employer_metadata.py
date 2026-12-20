"""Conflict-only employer verification from a job page's structured data."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import socket
from datetime import UTC, datetime, timedelta
from urllib.parse import urljoin, urlsplit

import aiohttp
from bs4 import BeautifulSoup

from job_bot.company_sources.cooldowns import defer_workday_pages, workday_host, workday_page_deferred
from job_bot.database import Database
from job_bot.models import JobPosting
from job_bot.utils.feed_normalization import is_aggregator_application_url, sanitize_application_url
from job_bot.utils.normalization import canonicalize_url, normalize_company_name, normalize_title
from job_bot.utils.http import DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, _cloudflare_challenge, retry_after_seconds
from job_bot.utils.posting_identity import PostingEvidence, same_posting_url


def extract_employer(html: str, url: str, title: str) -> str | None:
    nodes = []
    for script in BeautifulSoup(html, 'html.parser').select('script[type="application/ld+json"]'):
        try:
            pending = [json.loads(script.string or script.get_text())]
        except (ValueError, TypeError):
            continue
        while pending:
            value = pending.pop()
            if isinstance(value, list):
                pending.extend(value)
            elif isinstance(value, dict):
                nodes.append(value)
                if '@graph' in value:
                    pending.append(value['@graph'])
    references = {node['@id']: node for node in nodes if isinstance(node.get('@id'), str)}
    postings = [node for node in nodes if 'JobPosting' in (
        node.get('@type', []) if isinstance(node.get('@type'), list) else [node.get('@type')]
    )]
    employers = set()
    for posting in postings:
        if not isinstance(posting.get('title'), str) or normalize_title(posting['title']) != normalize_title(title):
            continue
        declared_url = posting.get('url')
        if declared_url:
            if not isinstance(declared_url, str) or not same_posting_url(
                canonicalize_url(urljoin(url, declared_url)), canonicalize_url(url),
            ):
                continue
        elif len(postings) != 1:
            continue
        organization = posting.get('hiringOrganization')
        if isinstance(organization, dict) and '@id' in organization and not organization.get('name'):
            reference = organization['@id']
            organization = references.get(reference) if isinstance(reference, str) else None
        name = organization.get('name') if isinstance(organization, dict) else None
        if (isinstance(name, str) and 1 < len(name.strip()) <= 200
                and normalize_company_name(name) not in {'', 'confidential', 'unknown', 'anonymous', 'n a'}):
            employers.add(name.strip())
    return next(iter(employers)) if len(employers) == 1 else None


class _PublicResolver(aiohttp.resolver.DefaultResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        addresses = await super().resolve(host, port, family)
        if not addresses or any(not ipaddress.ip_address(item['host']).is_global for item in addresses):
            raise OSError('Employer metadata requires a public address')
        return addresses


class EmployerMetadataResolver:
    def __init__(self, database: Database, user_agent: str) -> None:
        self.database = database
        self.user_agent = user_agent
        self._lock = asyncio.Lock()
        self.logger = logging.getLogger(__name__)

    async def for_conflicts(self, job: JobPosting) -> dict[str, str]:
        evidence = PostingEvidence.build(job.company, job.title, job.locations, job.canonical_url or job.url)
        conflicts = await self.database.company_conflict_urls(evidence)
        if not conflicts:
            return {}
        urls = sorted({evidence.url, *conflicts})
        if len(urls) > 4:
            return {}  # Bound work for ambiguous historical groups.
        async with self._lock:
            names = {url: await self._resolve(url, job.title) for url in urls}
        # Both sides require verified data; never overwrite only one source label.
        if not all(names.values()):
            return {}
        return {url: name for url, name in names.items() if name}

    async def _resolve(self, url: str, title: str) -> str | None:
        key = hashlib.sha256(f'{url.lower()}\n{normalize_title(title)}'.encode()).hexdigest()
        now = datetime.now(UTC)
        cached = await self.database.get_employer_metadata_cache(key)
        if cached and datetime.fromisoformat(cached['expires_at']) > now:
            return cached['employer']
        if await workday_page_deferred(self.database, url):
            return None
        name = None
        try:
            html = await self._fetch(url)
            if html is not None:
                name = extract_employer(html, url, title)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, RuntimeError):
            self.logger.debug('employer_metadata_unavailable url=%s', url)
        await self.database.set_employer_metadata_cache(key, {
            'url': url, 'title': title, 'employer': name,
            'expires_at': (now + timedelta(hours=24 if name else 1)).isoformat(),
        })
        return name

    async def _fetch(self, url: str) -> str | None:
        safe = sanitize_application_url(url).url
        if not safe or is_aggregator_application_url(safe):
            return None
        original_host = urlsplit(safe).hostname
        resolver = _PublicResolver()
        try:
            connector = aiohttp.TCPConnector(resolver=resolver)
            async with aiohttp.ClientSession(
                connector=connector, timeout=aiohttp.ClientTimeout(total=8),
                headers={'User-Agent': self.user_agent}, cookie_jar=aiohttp.DummyCookieJar(),
                trust_env=False,
            ) as session:
                async with asyncio.timeout(10):
                    for _ in range(4):
                        async with session.get(safe, allow_redirects=False) as response:
                            if _cloudflare_challenge(response.headers):
                                host = workday_host(safe)
                                if host:
                                    delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
                                                retry_after_seconds(response.headers.get('Retry-After')))
                                    await defer_workday_pages(self.database, host, delay)
                                    self.logger.info(
                                        'employer_metadata_verification_required provider=workday status=%s '
                                        'cooldown_seconds=%s impact=keep_source_labels next=defer_optional_page',
                                        response.status, delay,
                                    )
                                return None
                            if response.status in {301, 302, 303, 307, 308}:
                                safe = sanitize_application_url(urljoin(safe, response.headers.get('Location', ''))).url
                                if not safe or urlsplit(safe).hostname != original_host:
                                    return None
                                continue
                            if response.status != 200 or urlsplit(safe).path in {'', '/'}:
                                return None
                            body = bytearray()
                            async for chunk in response.content.iter_chunked(65536):
                                body.extend(chunk)
                                if len(body) > 1_000_000:
                                    return None
                            return body.decode('utf-8', errors='replace')
        finally:
            await resolver.close()
        return None
