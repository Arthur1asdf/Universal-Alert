"""Publish two labeled fixtures to development channels using an empty test database."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from dataclasses import replace
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import discord
import psycopg
from psycopg.conninfo import conninfo_to_dict

from consolidated.categories import classify_role
from job_bot.config import load_config
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.feed_publisher import TrackChannelPublisher
from job_bot.github_feeds import JobObservation


def validate_destinations(config, *, allow_shared_channels: bool = False) -> None:
    if config.bot_environment != "dev":
        raise RuntimeError("Run with BOT_ENV=dev")
    destinations = [config.channel_id_for_track(track) for track in ("internship", "new_grad")]
    destinations += [config.consolidated_channel_id_for_track(track) for track in ("internship", "new_grad")]
    if not all(destinations) or len(set(destinations)) != 4:
        raise RuntimeError("Configure four distinct development primary/category channels")
    production = {int(value) for key, value in os.environ.items()
                  if key.endswith("CHANNEL_ID") and value.strip().isdigit()}
    if production.intersection(destinations) and not allow_shared_channels:
        raise RuntimeError("Development smoke destinations overlap production channels")


async def run(database_url: str, *, allow_shared_channels: bool = False) -> None:
    config = load_config()
    validate_destinations(config, allow_shared_channels=allow_shared_channels)
    if not conninfo_to_dict(database_url).get("dbname", "").startswith("codex_smoke_"):
        raise RuntimeError("Use a disposable PostgreSQL database named codex_smoke_...")
    with psycopg.connect(database_url) as connection:
        if connection.execute("SELECT 1 FROM pg_tables WHERE schemaname='public'").fetchone():
            raise RuntimeError("Use an empty smoke database; existing data is never reset")
    # Fixture posts do not send role or operator notifications.
    config = replace(config, database_url=database_url, discord_alert_user_id=None,
                     discord_internship_alert_role_id=None, discord_new_grad_alert_role_id=None)
    database = Database(database_url)
    client = discord.Client(intents=discord.Intents.default())
    connection_task = None
    try:
        await database.initialize()
        # Delivery markers incorporate IDs. Avoid colliding with existing dev bot IDs.
        database._connection.execute("SELECT setval('canonical_jobs_id_seq', ?)", (int(time.time() * 1000),))
        database._connection.commit()
        async with client:
            connection_task = asyncio.create_task(client.start(config.discord_token))
            ready = asyncio.create_task(client.wait_until_ready())
            done, _ = await asyncio.wait({ready, connection_task}, timeout=60, return_when=asyncio.FIRST_COMPLETED)
            if ready not in done:
                ready.cancel()
                await asyncio.gather(ready, return_exceptions=True)
                if connection_task in done:
                    await connection_task
                raise RuntimeError("Discord did not become ready within 60 seconds")
            await ready
            publisher = TrackChannelPublisher(config, database)
            publisher.bind_client(client)
            pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
            run_id = uuid4().hex
            today = datetime.now(ZoneInfo(config.schedule_timezone)).date().isoformat()
            observations = [JobObservation(
                source_id="dev_smoke", source_label="DEVELOPMENT TEST", source_url="https://example.com",
                external_id=f"{run_id}-{track}", company="DEVELOPMENT TEST — not a real vacancy",
                title="Software Engineer — DEVELOPMENT TEST", locations=["New York, NY"],
                application_url=f"https://example.com/dev-smoke/{run_id}/{track}",
                track=track, posted_date=today,
                raw_data={"company_logo_url": "https://cdnjs.cloudflare.com/ajax/libs/twemoji/14.0.2/72x72/1f9cc.png"},
            ) for track in ("internship", "new_grad")]
            first = await pipeline.ingest_observations(observations, suppress_delivery=False)
            assert first.canonical_created == 2 and not first.errors, first
            duplicates = [replace(o, source_id="dev_smoke_other", external_id=f"other-{o.external_id}",
                                  application_url=o.application_url + "?utm_source=second-feed") for o in observations]
            repeat = await pipeline.ingest_observations(duplicates, suppress_delivery=False)
            assert repeat.duplicates == 2 and repeat.canonical_created == 0 and not repeat.errors, repeat
            assert await publisher.publish_pending() == (2, 0)
            rows = [dict(row) for row in database._connection.execute("SELECT * FROM canonical_jobs").fetchall()]
            links = []
            for row in rows:
                channel = await client.fetch_channel(int(row["channel_id"]))
                message = await channel.fetch_message(int(row["message_id"]))
                assert row["marker"] in message.embeds[0].footer.text
                links.append(message.jump_url)
                category = classify_role(row["title"], row["summary"])
                parent = await client.fetch_channel(config.consolidated_channel_id_for_track(row["track"]))
                thread = await publisher.consolidated_mirror._category_thread(parent, category, row["track"])
                mirrors = [m async for m in thread.history(limit=30)
                           if m.author.id == client.user.id and m.embeds
                           and row["marker"] in (m.embeds[0].footer.text or "")]
                assert len(mirrors) == 1, "Expected one category mirror per fixture"
                links.append(mirrors[0].jump_url)
            # Simulate a crash after Discord accepted a message but before saving its receipt.
            database._connection.execute("UPDATE canonical_jobs SET state='sending', message_id=NULL, sent_at=NULL WHERE id=?", (rows[0]["id"],))
            database._connection.commit()
            await database.close()
            database = Database(database_url)
            await database.initialize()
            publisher = TrackChannelPublisher(config, database)
            publisher.bind_client(client)
            pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
            restarted = await pipeline.ingest_observations(duplicates, suppress_delivery=False)
            assert restarted.duplicates == 2 and not restarted.errors, restarted
            assert await publisher.publish_pending() == (0, 1)
            assert await publisher.publish_pending() == (0, 0)
            assert await database.get_delivery_counts() == {"sent": 2}
            for row in rows:
                channel = await client.fetch_channel(int(row["channel_id"]))
                matches = [m async for m in channel.history(limit=30)
                           if m.author.id == client.user.id and m.embeds
                           and row["marker"] in (m.embeds[0].footer.text or "")]
                assert len(matches) == 1, "Restart must not repost an existing URL"
            tables = {r["tablename"] for r in database._connection.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname='public'").fetchall()}
            assert tables == {"canonical_jobs", "feed_state", "app_state"}
            print(json.dumps({"tables": sorted(tables), "sent": 2, "mirrored": 2,
                              "duplicates_blocked": 4, "crash_reconciled": 1,
                              "message_links": links}, indent=2))
    finally:
        await client.close()
        if connection_task:
            await asyncio.gather(connection_task, return_exceptions=True)
        await database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", required=True, help="Empty disposable codex_smoke_ PostgreSQL database")
    parser.add_argument("--allow-shared-channels", action="store_true",
                        help="Explicitly acknowledge that the intended dev channels share production IDs")
    args = parser.parse_args()
    asyncio.run(run(args.database_url, allow_shared_channels=args.allow_shared_channels))


if __name__ == "__main__":
    main()
