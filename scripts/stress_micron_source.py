"""Bounded live Micron checks: paced inventories and sampled details, no writes."""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time

from job_bot.company_sources.companies.micron import DETAIL_URL, SEARCH_URL, MicronSource
from job_bot.utils.http import AsyncHttpClient


class PacedClient(AsyncHttpClient):
    """Concurrency-safe paced request bursts, a budget, and no transport retries."""

    def __init__(self, interval: float, budget: int, *, burst_size: int = 1):
        super().__init__(timeout_seconds=20, retries=0, user_agent='CS-Job-Poster Micron validation/1.0')
        self.interval, self.budget = interval, budget
        self.burst_size = burst_size
        self.next_batch = 0.0
        self.remaining = 0
        self.reserved_requests = 0
        self.start_lock = asyncio.Lock()
        self.active = self.max_in_flight = 0
        self.latencies: list[float] = []
        self.statuses: dict[int, int] = {}

    async def request(self, method, url, **kwargs):
        if method != 'GET' or url not in {SEARCH_URL, DETAIL_URL}:
            raise RuntimeError('Live check permits only the two public Micron GET endpoints')
        async with self.start_lock:
            if self.reserved_requests >= self.budget:
                raise RuntimeError('Live request budget exhausted; no further requests sent')
            if not self.remaining:
                await asyncio.sleep(max(0, self.next_batch - time.monotonic()))
                self.next_batch = time.monotonic() + self.interval
                self.remaining = self.burst_size
            self.remaining -= 1
            self.reserved_requests += 1
        started = time.monotonic()
        self.active += 1
        self.max_in_flight = max(self.max_in_flight, self.active)
        response = None
        try:
            response = await super().request(method, url, **kwargs)
            # Include response-body transfer, not just time to response headers.
            await response.read()
        except BaseException:
            if response is not None:
                response.release()
            raise
        finally:
            self.active -= 1
            self.latencies.append(time.monotonic() - started)
        self.statuses[response.status] = self.statuses.get(response.status, 0) + 1
        if self.request_count % 10 == 0:
            print(json.dumps({'progress_requests': self.request_count, 'statuses': self.statuses}), flush=True)
        return response


async def run(rounds: int, interval: float, budget: int, detail_samples: int, concurrency: int = 10,
              verify_independent: bool = False) -> bool:
    started = time.monotonic()
    report = {'rounds': [], 'sample_details': [], 'success': False}
    async with PacedClient(interval, budget, burst_size=concurrency) as client:
        source = MicronSource(client)
        source.search_concurrency = concurrency
        previous_ids = None
        stable_ids = True
        try:
            for round_number in range(1, rounds + 1):
                before = time.monotonic()
                rows, requests = await source.fetch_inventory()
                ids = {row['id'] for row in rows}
                result = {'round': round_number, 'jobs': len(rows), 'unique_ids': len(ids),
                          'search_requests': requests, 'seconds': round(time.monotonic() - before, 3),
                          'inventory_metrics': source.inventory_metrics}
                if previous_ids is not None:
                    result.update(added_ids=len(ids - previous_ids), removed_ids=len(previous_ids - ids))
                    stable_ids = stable_ids and ids == previous_ids
                report['rounds'].append(result)
                print(json.dumps(result), flush=True)
                previous_ids = ids
            if verify_independent:
                class CompanyPrioritySource(MicronSource):
                    search_sort = 'hot'
                reference = CompanyPrioritySource(client)
                reference.search_concurrency = concurrency
                before = time.monotonic()
                reference_rows, reference_requests = await reference.fetch_inventory()
                reference_ids = {row['id'] for row in reference_rows}
                report['independent_comparison'] = {
                    'sort': reference.search_sort, 'unique_ids': len(reference_ids),
                    'missing_ids': len(reference_ids - ids), 'extra_ids': len(ids - reference_ids),
                    'primary_rounds_agree': stable_ids, 'search_requests': reference_requests,
                    'seconds': round(time.monotonic() - before, 3), 'inventory_metrics': reference.inventory_metrics,
                }
                if not stable_ids or reference_ids != ids:
                    raise RuntimeError('Independent inventory coverage comparison failed')
                report['coverage_verified'] = True
            candidates = [row for row in rows if source.candidate(row['name']) and source.us_locations(row)]
            for row in candidates[:detail_samples]:
                context = f'live detail sample job_id={row["id"]}'
                data, evidence = await source._get(DETAIL_URL,
                    {'domain': 'micron.com', 'position_id': str(row['id'])}, context)
                detail = source._envelope(data, evidence, context, DETAIL_URL)
                source._validate_row(detail, evidence, context, DETAIL_URL)
                fields = ('id', 'atsJobId', 'name', 'postedTs', 'locations', 'standardizedLocations', 'positionUrl')
                mismatches = [key for key in fields if detail[key] != row[key]]
                if mismatches:
                    raise RuntimeError('Sample detail/search mismatch in fields: ' + ', '.join(mismatches))
                observation = source.to_observation(detail)
                report['sample_details'].append({'job_id': row['id'], 'identity_matches': True,
                                                'eligible_track': observation.track if observation else None})
            report['success'] = True
        except Exception as error:
            # Adapter diagnostics are safe; unexpected errors export type only.
            from job_bot.company_sources.companies.micron import MicronResponseError
            from job_bot.utils.http import RateLimitError
            report['error'] = str(error) if isinstance(error, (MicronResponseError, RateLimitError)) else type(error).__name__
        report.update(requests=client.request_count, statuses=client.statuses,
                      seconds=round(time.monotonic() - started, 3), request_budget=budget,
                      search_concurrency=concurrency, max_in_flight=client.max_in_flight,
                      request_burst_size=concurrency, minimum_burst_interval=interval)
        if client.latencies:
            ordered = sorted(client.latencies)
            report.update(latency_median_seconds=round(statistics.median(ordered), 3),
                          latency_p95_seconds=round(ordered[min(len(ordered) - 1, int(len(ordered) * .95))], 3),
                          latency_max_seconds=round(max(ordered), 3))
    print(json.dumps(report, indent=2, sort_keys=True), flush=True)
    return report['success']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rounds', type=int, default=2)
    parser.add_argument('--interval', type=float, default=1.0, help='Minimum seconds between request bursts')
    parser.add_argument('--concurrency', type=int, choices=range(1, 11), default=10)
    parser.add_argument('--budget', type=int, default=220)
    parser.add_argument('--detail-samples', type=int, default=5)
    parser.add_argument('--verify-independent', action='store_true',
                        help='Require identical primary rounds and compare the full Company priority inventory')
    args = parser.parse_args()
    if not 1 <= args.rounds <= 3 or not 0.5 <= args.interval <= 10 or not 1 <= args.budget <= 1000 or not 0 <= args.detail_samples <= 10:
        parser.error('Use 1–3 rounds, interval 0.5–10s, budget 1–1000, and 0–10 detail samples')
    if args.verify_independent and args.rounds < 2:
        parser.error('Independent verification requires at least two primary rounds')
    raise SystemExit(0 if asyncio.run(run(args.rounds, args.interval, args.budget, args.detail_samples,
                                        args.concurrency, args.verify_independent)) else 1)


if __name__ == '__main__':
    main()
