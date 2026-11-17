"""Bounded public XML discovery with durable, change-driven detail batches."""
from __future__ import annotations

import hashlib
import json
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import replace
from urllib.parse import urlsplit

from job_bot.company_sources.detail_policy import blocked_detail, valid_checkpoint_entry, checkpoint_due
from job_bot.company_sources.detail_cache import checking_details
from job_bot.company_sources.records import skip_record
from job_bot.company_sources.public_json import PublicJsonSource
from job_bot.utils.http import HttpResponseError

NS = '{http://www.sitemaps.org/schemas/sitemap/0.9}'


class SitemapSource(PublicJsonSource):
    """Subclasses validate employer identities and read individual job pages.

    State is proposed only: the runner commits it after successful ingestion.
    All URLs get details, including ambiguous slugs, so discovery loses no roles.
    """
    sitemap_urls = ()
    max_sitemaps = 20
    max_rows = 20000
    max_xml_chars = 10_000_000
    batch_size = 100
    checkpoint_version = 2

    def __init__(self, http_client):
        super().__init__(http_client)
        self._checkpoint = {}
        self.requires_baseline = True

    def restore_checkpoint(self, value):
        self._checkpoint = {}
        self.requires_baseline = True
        if value is None:
            return
        self.context = 'restore sitemap checkpoint'
        try:
            if not isinstance(value, str) or len(value) > 4_000_000:
                raise ValueError
            data = json.loads(value)
            if not isinstance(data, dict):
                raise ValueError
            if data.get('version') not in (1, self.checkpoint_version):
                return
            entries = data['entries']
            if not isinstance(entries, dict) or len(entries) > self.max_rows:
                raise ValueError
            for key, entry in entries.items():
                if (not isinstance(key, str) or not re.fullmatch('[a-f0-9]{64}', key)
                        or not valid_checkpoint_entry(entry)
                        or not isinstance(entry[0], str) or not re.fullmatch('[a-f0-9]{64}', entry[0])
                        or type(entry[1]) not in (int, float) or not 0 <= entry[1] <= time.time() + 300):
                    raise ValueError
        except (ValueError, KeyError, TypeError, RecursionError):
            self.fail('bounded versioned sitemap fingerprints and check times', 'invalid saved checkpoint; contents omitted')
        self._checkpoint = entries
        self.requires_baseline = False

    def sitemap_child(self, url):
        """Only explicitly allowed same-provider child sitemap paths are followed."""
        return False

    def job_identity(self, url):
        raise NotImplementedError

    async def read_job(self, url, job_id):
        raise NotImplementedError

    async def inventory(self):
        queue = list(self.sitemap_urls)
        visited, jobs, invalid = set(), {}, 0
        while queue:
            url = queue.pop(0)
            if url in visited:
                self.fail('acyclic non-repeating sitemap index', 'repeated sitemap reference')
            if len(visited) >= self.max_sitemaps:
                self.fail(f'at most {self.max_sitemaps} sitemap documents', 'sitemap document limit exceeded')
            visited.add(url)
            body = await self.request_text('GET', url, 'sitemap inventory', allow_redirects=False,
                                           headers={'Accept': 'application/xml, text/xml'})
            self.evidence.update(sitemap_documents=len(visited), max_sitemaps=self.max_sitemaps,
                                 max_xml_chars=self.max_xml_chars)
            self.reject_html_response(body, 'sitemap XML')
            if len(body) > self.max_xml_chars or re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', body, re.I):
                self.fail('bounded XML without DTD/entities', 'oversized or prohibited XML declarations')
            try:
                root = ET.fromstring(body)
            except (ET.ParseError, ValueError, RecursionError):
                self.fail('valid sitemap XML', 'malformed XML envelope')
            self.evidence['body_kind'] = 'XML'
            if root.tag not in (NS + 'urlset', NS + 'sitemapindex'):
                self.fail('sitemap namespace urlset or sitemapindex', 'unexpected XML root')
            is_index = root.tag == NS + 'sitemapindex'
            expected = NS + ('sitemap' if is_index else 'url')
            for entry in root:
                if entry.tag != expected:
                    self.fail('sitemap entries matching root type', 'unexpected XML child')
                locs = entry.findall(NS + 'loc')
                if len(locs) != 1 or not locs[0].text:
                    invalid += 1
                    continue
                loc = locs[0].text.strip()
                if is_index:
                    if self.sitemap_child(loc):
                        queue.append(loc)
                    continue
                identity = self.job_identity(loc)
                if identity is None:
                    invalid += 1
                    continue
                job_id, canonical = identity
                if job_id in jobs and jobs[job_id] != canonical:
                    self.fail('one canonical job URL per ID', f'conflicting job_id={job_id}')
                jobs[job_id] = canonical
                if len(jobs) > self.max_rows:
                    self.fail(f'at most {self.max_rows} distinct jobs', 'job inventory limit exceeded')
            if is_index and not queue and not jobs:
                self.fail('at least one recognized job sitemap in index', 'no supported child sitemap')
        self.rows, self.unique_ids = len(jobs), len(jobs)
        return jobs, invalid

    @staticmethod
    def fingerprint(value):
        return hashlib.sha256(value.encode()).hexdigest()

    async def fetch(self):
        self.begin()
        jobs, invalid = await self.inventory()
        now = time.time()
        proposed = {self.fingerprint(jid): self._checkpoint[self.fingerprint(jid)]
                    for jid in jobs if self.fingerprint(jid) in self._checkpoint}
        pending = []
        for jid, url in jobs.items():
            key, fingerprint = self.fingerprint(jid), self.fingerprint(url)
            previous = proposed.get(key)
            # Sitemap lastmod can be a generation timestamp; never use it as a
            # date or sole refresh trigger. Unchanged completed details stay cached.
            if checkpoint_due(previous, fingerprint, now):
                pending.append((jid, url, key, fingerprint))
        pending.sort(key=lambda entry: (proposed.get(entry[2], ['', 0])[1], entry[0]))
        observed, rejected = [], invalid
        batch_limit = min(self.batch_size, self.max_details)
        if batch_limit < 1:
            self.fail('positive detail batch limit', 'invalid detail batch configuration')
        for jid, url, key, fingerprint in pending[:batch_limit]:
            self.context = f'detail job_id={jid} GET {url}'
            try:
                with blocked_detail(self.source_id, checkpointed=True) as attempt:
                    with checking_details([attempt]):
                        observation = await self.read_job(url, jid)
                if attempt.blocked:
                    proposed[key] = [fingerprint, now, 'blocked']
                    rejected += 1
                    continue
            except HttpResponseError as error:
                if error.status not in (404, 410):
                    raise
                observation = None
                attempt.valid = False
                skip_record(self.source_id, f'detail_http_{error.status}')
            if observation is not None:
                observed.append((jid, observation))
            else:
                rejected += 1
            proposed[key] = [fingerprint, now] + ([] if attempt.valid else ['blocked'])
        final, _ = await self.inventory()
        conflicting = [jid for jid in jobs.keys() & final.keys() if jobs[jid] != final[jid]]
        if conflicting:
            self.fail('consistent URLs for repeated sitemap identities', f'changed_urls={len(conflicting)}')
        # A job appearing in only one valid inventory is an individual skip.
        # New final-pass URLs remain unchecked and will be read on the next run.
        observations = [o for jid, o in observed if jid in final]
        rejected += sum(jid not in final for jid, _ in observed)
        final_keys = {self.fingerprint(jid) for jid in final}
        proposed = {key: entry for key, entry in proposed.items() if key in final_keys}
        result = self.result(observations, rejected)
        return replace(result, checkpoint=json.dumps({'version': self.checkpoint_version, 'entries': proposed}, sort_keys=True),
                       continue_after_checkpoint=len(pending) > batch_limit)


def same_host_job(value, host, pattern):
    if not isinstance(value, str):
        return None
    try:
        u = urlsplit(value)
        match = re.fullmatch(pattern, u.path)
        if u.scheme == 'https' and u.netloc == host and not u.query and not u.fragment and match:
            return match[1], value
    except ValueError:
        pass
    return None
