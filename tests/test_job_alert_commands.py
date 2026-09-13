from __future__ import annotations

from dataclasses import asdict
from types import SimpleNamespace

import discord
import pytest
from discord import app_commands

from job_bot.database import Database
from job_bot.github_feeds import JobObservation
from job_bot.job_alert_commands import register_job_alert_command
from job_bot.mvp_runtime import align_delivery_channels
from job_bot.utils.feed_normalization import role_signature
from job_bot.utils.normalization import normalize_job_posting


async def _ingest_job(
    database: Database,
    *,
    source_id: str,
    external_id: str,
    channel_id: int | None,
    suppress: bool,
    track: str = "new_grad",
):
    title = "Software Engineer Intern" if track == "internship" else "Software Engineer"
    observation = JobObservation(
        source_id=source_id,
        source_label=source_id,
        source_url=f"https://github.com/{source_id}/jobs",
        external_id=external_id,
        company="Example Corp",
        title=title,
        locations=["Austin, TX"],
        application_url=f"https://jobs.example.com/{external_id}",
        track=track,
        cycle="2027",
    )
    job = normalize_job_posting(observation.to_job_posting())
    return await database.ingest_feed_job(
        job=job,
        source_id=source_id,
        external_id=external_id,
        source_label=source_id,
        source_url=observation.source_url,
        source_ref="",
        posted_date=None,
        payload=asdict(observation),
        canonical_keys={
            role_signature(
                track=job.track,
                company=job.normalized_company,
                title=job.normalized_title,
                cycle=job.season_term,
                normalized_locations=job.normalized_locations,
            )
        },
        channel_id=channel_id,
        suppress_delivery=suppress,
    )


@pytest.mark.asyncio
async def test_environment_channel_change_moves_pending_track_delivery(
    config_factory,
) -> None:
    config = config_factory()
    config.discord_new_grad_channel_id = None
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _ingest_job(
            database,
            source_id="source-a",
            external_id="grad-a",
            channel_id=222,
            suppress=False,
        )
        config.discord_new_grad_channel_id = 333
        await align_delivery_channels(config, database)

        assert await database.list_deliveries_for_send(222) == []
        assert len(await database.list_deliveries_for_send(333)) == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_member_can_toggle_configured_digest_alert_role(config_factory) -> None:
    class FakeRole:
        def __init__(self, role_id: int, position: int) -> None:
            self.id = role_id
            self.position = position
            self.managed = False

        def is_default(self) -> bool:
            return False

        def __ge__(self, other) -> bool:
            return self.position >= other.position

    class FakeMember:
        def __init__(self) -> None:
            self.roles = []

        async def add_roles(self, role, *, reason):
            self.roles.append(role)

        async def remove_roles(self, role, *, reason):
            self.roles.remove(role)

    class FakeGuild:
        def __init__(self, role, member) -> None:
            self._role = role
            self._member = member
            self.me = SimpleNamespace(
                guild_permissions=SimpleNamespace(manage_roles=True),
                top_role=SimpleNamespace(position=10),
            )

        def get_role(self, role_id):
            return self._role if role_id == self._role.id else None

        async def fetch_member(self, _member_id):
            return self._member

    class FakeResponse:
        def __init__(self) -> None:
            self.messages = []

        async def send_message(self, message, *, ephemeral):
            self.messages.append((message, ephemeral))

    config = config_factory()
    config.discord_internship_alert_role_id = 555
    database = Database(config.sqlite_db_path)
    client = discord.Client(intents=discord.Intents.default())
    tree = app_commands.CommandTree(client)
    role = FakeRole(555, 1)
    member = FakeMember()
    guild = FakeGuild(role, member)
    response = FakeResponse()
    interaction = SimpleNamespace(
        guild=guild,
        user=SimpleNamespace(id=42),
        response=response,
    )
    try:
        register_job_alert_command(tree, config=config)
        command = tree.get_command("job-alert")
        assert command is not None
        choice = app_commands.Choice(name="Internships", value="internship")

        await command.callback(interaction, choice)  # type: ignore[arg-type]
        assert member.roles == [role]
        assert "will receive internship digest pings" in response.messages[-1][0]

        await command.callback(interaction, choice)  # type: ignore[arg-type]
        assert member.roles == []
        assert "will no longer receive internship digest pings" in response.messages[-1][0]
    finally:
        await client.close()
        await database.close()


@pytest.mark.asyncio
async def test_sent_job_is_not_reposted_after_channel_change(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        first = await _ingest_job(
            database,
            source_id="source-a",
            external_id="grad-a",
            channel_id=222,
            suppress=False,
        )
        delivery = (await database.list_deliveries_for_send(222))[0]
        await database.mark_delivery_sent(
            delivery_id=int(delivery["id"]),
            canonical_id=first.canonical_id,
            track="new_grad",
            channel_id=222,
            message_id=999,
        )
        config.discord_new_grad_channel_id = 333
        await align_delivery_channels(config, database)

        duplicate = await _ingest_job(
            database,
            source_id="source-b",
            external_id="grad-b",
            channel_id=333,
            suppress=False,
        )

        assert duplicate.canonical_id == first.canonical_id
        assert await database.list_delivery_channel_ids_for_send() == []
        assert await database.get_delivery_counts() == {"sent": 1}
    finally:
        await database.close()
