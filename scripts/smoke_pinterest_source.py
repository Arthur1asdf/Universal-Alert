"""Read Pinterest's live inventory without loading credentials or sending messages."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter
from dataclasses import asdict

from job_bot.company_sources.companies.pinterest import PinterestSource
from job_bot.utils.http import AsyncHttpClient


async def run(show: int) -> None:
    async with AsyncHttpClient(
        timeout_seconds=30, retries=2, user_agent="CS-Job-Poster Pinterest smoke test/1.0",
    ) as http_client:
        result = await PinterestSource(http_client).fetch()
    jobs = []
    for observation in result.observations[:show]:
        record = asdict(observation)
        record.pop("raw_data")
        jobs.append(record)
    print(json.dumps({
        "source_id": result.source_id,
        "requests_made": result.pages_checked,
        "adapted": len(result.observations),
        "rejected": result.rejected,
        "tracks": dict(Counter(job.track for job in result.observations)),
        "jobs": jobs,
    }, indent=2, sort_keys=True))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--show", type=int, default=10, help="maximum accepted jobs to print")
    args = parser.parse_args()
    if args.show < 0:
        parser.error("--show must not be negative")
    asyncio.run(run(args.show))


if __name__ == "__main__":
    main()
