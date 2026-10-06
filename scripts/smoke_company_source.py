"""Verify a registered public company source without credentials, DB writes, or Discord."""
from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter
from dataclasses import asdict

from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY, create_company_source
from job_bot.utils.http import AsyncHttpClient


async def run(source: str, show: int) -> None:
    async with AsyncHttpClient(timeout_seconds=30, retries=2, user_agent="CS-Job-Poster source verification/1.0") as client:
        result = await create_company_source(source, client).fetch()
    jobs = []
    for observation in result.observations[:show]:
        row = asdict(observation)
        row.pop("raw_data")
        jobs.append(row)
    print(json.dumps({"source_id": result.source_id, "requests_made": result.pages_checked,
                      "adapted": len(result.observations), "rejected": result.rejected,
                      "tracks": dict(Counter(o.track for o in result.observations)), "jobs": jobs}, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=sorted(COMPANY_SOURCE_REGISTRY))
    parser.add_argument("--show", type=int, default=10)
    args = parser.parse_args()
    if args.show < 0:
        parser.error("--show must not be negative")
    asyncio.run(run(args.source, args.show))


if __name__ == "__main__":
    main()
