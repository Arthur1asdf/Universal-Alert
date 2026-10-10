"""Compare normal and batched ingestion on identical disposable SQLite snapshots."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import shutil
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.github_feeds import JobObservation
from job_bot.models import AppConfig


def config(path: Path) -> AppConfig:
    # Deliberately avoid loading .env or connecting to Discord/production databases.
    return AppConfig(
        discord_token="", discord_channel_id=111, discord_new_grad_channel_id=222,
        discord_log_channel_id=None, schedule_timezone="UTC", database_url="",
        sqlite_db_path=str(path), company_blacklist=[], log_level="WARNING",
        enable_new_grad_source=True, request_timeout_seconds=1, request_retries=0,
        source_concurrency=1, publish_delay_seconds=0, user_agent="benchmark",
        company_seed_path="",
    )


async def benchmark(total: int, new: int, companies: int) -> dict:
    items = [JobObservation(
        source_id="benchmark", source_label="Benchmark", source_url="https://example.invalid/feed",
        external_id=str(index), company=f"Employer {index % companies}",
        title=f"Software Engineer Intern - Team {index % 25}", locations=["Austin, TX"],
        application_url=f"https://example.invalid/jobs/{index + 10000}",
        track="internship", posted_date="2026-01-01",
    ) for index in range(total)]
    report = {"observations": total, "unchanged": total - new, "new": new, "companies": companies}
    with tempfile.TemporaryDirectory(prefix="jobbot-ingest-benchmark-") as directory:
        seed = Path(directory) / "seed.sqlite"
        database = Database(str(seed))
        await database.initialize()
        try:
            pipeline = FeedPipeline(config=config(seed), database=database, publisher=None)
            seeded = await pipeline.ingest_observations(items[:total - new], suppress_delivery=True)
            if seeded.errors:
                raise RuntimeError("Benchmark seed failed")
        finally:
            await database.close()
        for mode in ("normal", "batched"):
            path = Path(directory) / f"{mode}.sqlite"
            shutil.copyfile(seed, path)
            database = Database(str(path))
            await database.initialize()
            try:
                pipeline = FeedPipeline(config=config(path), database=database, publisher=None)
                if mode == "normal":
                    async def no_fast_path(entries):
                        return [False] * len(entries)
                    database.unchanged_feed_hints = no_fast_path
                counts = {"statements": 0, "commits": 0}
                for method, counter in (("execute", "statements"), ("commit", "commits")):
                    original = getattr(database._connection, method)
                    def counted(*args, _original=original, _counter=counter, **kwargs):
                        counts[_counter] += 1
                        return _original(*args, **kwargs)
                    setattr(database._connection, method, counted)
                started = time.perf_counter()
                stats = await pipeline.ingest_observations(items, suppress_delivery=True)
                elapsed = time.perf_counter() - started
                assert not stats.errors, stats.errors
                assert stats.duplicates == total - new and stats.canonical_created == new
                report[mode] = {"seconds": round(elapsed, 3), **counts, "stats": asdict(stats)}
                report[mode]["stats"].pop("new_job_titles")
            finally:
                await database.close()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=1000)
    parser.add_argument("--new", type=int, default=8)
    parser.add_argument("--companies", type=int, default=100)
    args = parser.parse_args()
    if not 0 <= args.new <= args.jobs or args.jobs < 1 or args.companies < 1:
        parser.error("Require jobs >= 1, companies >= 1 and 0 <= new <= jobs")
    logging.basicConfig(level=logging.WARNING)
    print(json.dumps(asyncio.run(benchmark(args.jobs, args.new, args.companies)), indent=2))


if __name__ == "__main__":
    main()
