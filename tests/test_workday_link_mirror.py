from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from job_bot.database import Database
from job_bot.error_alerts import DiscordErrorAlerts, capture_error_logs
from job_bot.feed_publisher import TrackChannelPublisher
from job_bot.scrape_status import ScrapeStatusReporter
from job_bot.workday_link_mirror import WorkdayLinkMirror, workday_links
from test_feed_publisher_mvp import FakeChannel, FakeClient, _create_pending_delivery
from test_log_threads import setup_logs


URL = "https://example.wd5.myworkdayjobs.com/en-US/External/job/US/Software-Intern_R123"
SITE_URL = "https://wd5.myworkdaysite.com/recruiting/example/jobs/job/US/Intern_R124"


def test_collects_all_displayed_workday_links_once_without_lookalikes():
    embed = discord.Embed(url=URL, description=f"[Apply]({URL}) and <{SITE_URL}>.")
    embed.add_field(name="Apply", value=f"{URL}?source=bot&amp;lang=en")
    for bad in (
        "https://myworkdayjobs.com.evil.example/job/1", "https://notmyworkdayjobs.com/job/1",
        "https://evil.example/myworkdayjobs.com", "https://evil.example/?next=" + URL,
        "https://user:secret@example.myworkdayjobs.com/job/1",
        "https://example.myworkdayjobs.com:invalid/job/1", "https://jobs.example.com/1",
    ):
        embed.add_field(name="Other", value=bad)
    assert workday_links(f"{URL} @everyone", embed) == [URL, SITE_URL, URL + "?source=bot&lang=en"]
    parenthesized = URL + "_(US)"
    assert workday_links(None, discord.Embed(description=f"[Apply]({parenthesized})")) == [parenthesized]


@pytest.fixture
def mirror(config_factory):
    config = config_factory()
    config.consolidated_internship_channel_id = 333
    config.consolidated_new_grad_channel_id = 444
    config.workday_copy_channel_id = 555
    manager = WorkdayLinkMirror(config)
    destination = FakeChannel([], channel_id=555)
    manager.client = FakeClient({555: destination})
    return manager, destination


async def copy(manager, **overrides):
    arguments = dict(track="internship", category="swe", source_channel_id=333,
                     source_thread_id=777, source_message_id=888, content=None,
                     embed=discord.Embed(url=URL))
    await manager.copy_links(**(arguments | overrides))


@pytest.mark.asyncio
async def test_only_links_are_sent_and_mentions_are_disabled(mirror):
    manager, destination = mirror
    embed = discord.Embed(url=URL, description=f"@everyone [Apply]({SITE_URL})")
    await copy(manager, embed=embed, content=f"<@12345> {URL}")
    assert destination.contents == [URL, SITE_URL]
    assert destination.sent == [None, None]
    assert all(value.to_dict() == discord.AllowedMentions.none().to_dict()
               for value in destination.allowed_mentions)


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [
    {"track": "new_grad", "source_channel_id": 444}, {"category": "data_ai"},
    {"source_channel_id": 111}, {"source_channel_id": 999},
    {"embed": discord.Embed(url="https://jobs.example.com/1")},
    {"embed": discord.Embed(url=URL).set_footer(text="jobbot:digest:111:today")},
])
async def test_unselected_sources_and_non_workday_posts_do_not_copy(mirror, overrides):
    manager, destination = mirror
    await copy(manager, **overrides)
    assert destination.contents == []


@pytest.mark.asyncio
async def test_disabled_and_exact_thread_selection(mirror):
    manager, destination = mirror
    manager.config.workday_copy_channel_id = None
    await copy(manager)
    assert not destination.contents
    manager.config.workday_copy_channel_id = 555
    manager.config.workday_copy_thread = "777"
    await copy(manager, source_thread_id=778)
    assert not destination.contents
    await copy(manager)
    assert destination.contents == [URL]


@pytest.mark.asyncio
@pytest.mark.parametrize("selected_track", ["internship", "new_grad"])
@pytest.mark.parametrize("failure", [None, "personal", "consolidated"])
async def test_real_publisher_copies_selected_swe_only_and_preserves_receipts(config_factory, selected_track, failure):
    config = config_factory()
    config.consolidated_internship_channel_id, config.consolidated_new_grad_channel_id = 333, 444
    config.workday_copy_channel_id, config.workday_copy_track = 555, selected_track
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        channels = {key: FakeChannel([], channel_id=key) for key in (111, 222, 333, 444, 555)}
        if failure:
            for key in ([555] if failure == "personal" else [333, 444]):
                channels[key].send_error = TimeoutError("private-secret")
        for track, channel in (("internship", 111), ("new_grad", 222)):
            for role, title in (("swe", "Software Engineer Intern"), ("data", "Data Scientist Intern")):
                await _create_pending_delivery(
                    database, track=track, channel_id=channel, external_id=f"{track}-{role}",
                    title=title, application_url=f"{URL}-{track}-{role}",
                )
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channels))
        assert await publisher.publish_pending() == (4, 0)
        assert await database.get_delivery_counts() == {"sent": 4}
        assert channels[555].contents == ([] if failure else [f"{URL}-{selected_track}-swe"])
        assert await publisher.publish_pending() == (0, 0)
        assert len(channels[555].contents) == (0 if failure else 1)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["permissions", "collision", "missing", "type", "unbound", "oversize", "http", "partial"])
async def test_failed_copies_reach_operator_with_safe_metrics_and_recovery(mirror, config_factory, route):
    manager, destination = mirror
    if route == "permissions":
        destination.permissions.send_messages = False
    elif route == "collision":
        manager.config.workday_copy_channel_id = 333
    elif route == "missing":
        manager.client.channels.clear()
    elif route == "type":
        destination.type = discord.ChannelType.public_thread
    elif route == "unbound":
        manager.client = None
    elif route == "http":
        destination.send_error = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), {"code": 50013, "message": "private-secret"},
        )
    elif route == "partial":
        destination.send = AsyncMock(side_effect=[SimpleNamespace(id=1), TimeoutError("private-secret")])
    embed = discord.Embed(url=URL, description=SITE_URL if route != "oversize" else URL + "x" * 2000)
    router, _ = setup_logs(config_factory)
    handler = DiscordErrorAlerts(router)
    manager.logger.addHandler(handler)
    try:
        with capture_error_logs() as errors:
            await copy(manager, embed=embed)
    finally:
        manager.logger.removeHandler(handler)
    assert len(errors) == 1
    router.config.discord_alert_user_id = 261567689770795009
    reporter = ScrapeStatusReporter(router.config, log_threads=router)
    reporter.bind_client(router.client)
    await reporter.report(feed_group="core", elapsed_seconds=1, stats=SimpleNamespace(failure_details=errors))
    thread = await router.thread_for("core")
    attachment = thread.files[-1].decode()
    rendered = str(thread.sent[-1].to_dict())
    for section in ("Operation:", "Observed:", "Metrics:", "Expected:", "Impact:", "Next:", "Cause:"):
        assert section in rendered
    for evidence in ("source_thread=777", "source_message=888", "links_found=2", "operation=",
                     "unavailable", "receipts remain valid", "no automatic replay"):
        assert evidence in attachment
    assert "private-secret" not in attachment
    assert thread.contents[-1] == "<@261567689770795009>"
    if route == "partial":
        assert "links_attempted=2" in attachment and "links_confirmed=1" in attachment
    elif route == "http":
        assert "HTTP 403" in attachment and "discord_code=50013" in attachment
    else:
        assert "links_attempted=0" in attachment and "links_confirmed=0" in attachment
        assert not destination.contents
