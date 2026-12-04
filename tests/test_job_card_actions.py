import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from job_bot.database import Database
from job_bot.error_alerts import DiscordErrorAlerts, capture_error_logs
from job_bot.feed_publisher import TrackChannelPublisher
from job_bot.job_card_actions import COPY_LINK_CUSTOM_ID, JobCardActions, job_card_view, logger
from job_bot.mvp_runtime import FeedDiscordClient
from job_bot.scrape_status import ScrapeStatusReporter
from test_feed_publisher_mvp import FakeChannel, FakeClient, _create_pending_delivery
from test_log_threads import setup_logs


URL = "https://careers.example.com/JobDetail?jobId=131799&Signature=AbC%2F123+Z#Apply"


def interaction_for(embed):
    return SimpleNamespace(
        channel_id=111, message=SimpleNamespace(id=777, embeds=[embed]), extras={},
        response=SimpleNamespace(send_message=AsyncMock()),
    )


@pytest.mark.asyncio
async def test_startup_dispatches_old_cards_without_saved_job_or_message_state(config_factory):
    embed = discord.Embed(url=URL, description="[Fallback](https://fallback.example/job)")
    sent_view = job_card_view([embed])
    button = sent_view.to_components()[0]["components"][0]
    assert button["label"] == "Copy link"
    assert button["custom_id"] == COPY_LINK_CUSTOM_ID
    assert button["style"] == discord.ButtonStyle.secondary.value
    assert "url" not in button
    assert sent_view.is_finished()  # No permanent handler allocation per posted job.

    for _ in range(2):  # Both initial startup and a fresh process's startup.
        client = FeedDiscordClient(config=config_factory(), pipeline=SimpleNamespace(),
                                   company_source_pipeline=SimpleNamespace(), publisher=SimpleNamespace())
        client.error_alerts.start = Mock()
        try:
            await client.setup_hook()
            assert len(client.persistent_views) == 1
            handler = client.persistent_views[0]
            assert handler.is_persistent() and not handler.is_finished()
            assert handler.children[0].custom_id == button["custom_id"]
            # Use the real SDK send/dispatch path with only transport mocked.
            state = client._connection
            state.http.send_message = AsyncMock(return_value={})
            state.create_message = Mock(return_value=SimpleNamespace(id=777))
            channel = SimpleNamespace(_state=state, _get_channel=AsyncMock(return_value=SimpleNamespace(id=111)))
            await discord.abc.Messageable.send(channel, embed=embed, view=sent_view)
            payload = state.http.send_message.call_args.kwargs["params"].payload
            assert payload["components"][0]["components"][0] == button
            assert list(state._view_store._views) == [None]
            interaction = interaction_for(discord.Embed.from_dict(embed.to_dict()))
            interaction.data = {"custom_id": COPY_LINK_CUSTOM_ID, "component_type": 2}
            responded = asyncio.Event()
            interaction.response.send_message.side_effect = lambda *args, **kwargs: responded.set()
            state._view_store.dispatch_view(2, COPY_LINK_CUSTOM_ID, interaction)
            await asyncio.wait_for(responded.wait(), 1)
            args, options = interaction.response.send_message.call_args
            assert args[0] == f"Copy the application link below:\n```\n{URL}\n```"
            assert options["ephemeral"] is True
            assert options["suppress_embeds"] is True
            assert options["allowed_mentions"].to_dict() == {"parse": []}
        finally:
            await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [URL + "x" * 2000, URL + "```@everyone"], ids=["long", "markdown"])
async def test_long_or_markdown_urls_are_preserved_in_private_attachment(url):
    interaction = interaction_for(discord.Embed(url=url))
    captured = []

    async def respond(content, **options):
        captured.append(options["file"].fp.read().decode())
        assert len(content) <= 2000
        assert options["file"].filename == "application-link.txt"
        assert options["ephemeral"] is True
        assert options["allowed_mentions"].to_dict() == {"parse": []}

    interaction.response.send_message.side_effect = respond
    await JobCardActions().children[0].callback(interaction)
    assert captured == [url]


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [None, "javascript:alert(1)", "https:///path", "https://user:secret@example.com",
                                 "https://example.com:invalid/job", "https://example.com/\n@everyone"])
async def test_unavailable_links_have_private_help_and_no_new_button(url):
    embed = discord.Embed(url=url)
    assert job_card_view([embed]) is None
    interaction = interaction_for(embed)
    await JobCardActions().children[0].callback(interaction)
    args, options = interaction.response.send_message.call_args
    assert "unavailable" in args[0]
    assert options["ephemeral"] is True
    assert options["allowed_mentions"].to_dict() == {"parse": []}


@pytest.mark.asyncio
async def test_missing_message_or_embeds_stays_private():
    assert job_card_view([]) is None
    for message in (None, SimpleNamespace(embeds=[])):
        interaction = interaction_for(discord.Embed())
        interaction.message = message
        await JobCardActions().children[0].callback(interaction)
        assert interaction.response.send_message.call_args.kwargs["ephemeral"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("track,primary_id,consolidated_id,direct_id", [
    ("internship", 111, 333, 555), ("new_grad", 222, 444, 666),
])
async def test_buttons_reach_primary_category_and_all_jobs_cards(
    config_factory, track, primary_id, consolidated_id, direct_id,
):
    config = config_factory()
    config.consolidated_internship_channel_id, config.consolidated_new_grad_channel_id = 333, 444
    config.direct_scraper_intern_channel, config.direct_scraper_new_grad_channel = 555, 666
    channels = {key: FakeChannel([], channel_id=key) for key in (111, 222, 333, 444, 555, 666)}
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database, track=track, channel_id=primary_id,
                                       source_id="company_api_example", application_url=URL)
        publisher = TrackChannelPublisher(config, database)
        publisher._resolve_logo_url = AsyncMock(return_value=None)
        publisher.bind_client(FakeClient(channels))
        assert await publisher.publish_pending() == (1, 0)
        category_threads = [message.thread for channel_id in (consolidated_id, direct_id)
                            for message in channels[channel_id].messages if message.thread.sent]
        all_jobs = next(thread for thread in channels[direct_id].extra_threads if thread.name == "All Jobs")
        assert len(category_threads) == 2
        for destination in (channels[primary_id], *category_threads, all_jobs):
            assert len(destination.views) == 1
            assert destination.views[0].children[0].label == "Copy link"
            interaction = interaction_for(destination.sent[0])
            await JobCardActions().children[0].callback(interaction)
            assert f"\n{URL}\n" in interaction.response.send_message.call_args.args[0]
        for channel_id in (consolidated_id, direct_id):
            assert all(view is None for view in channels[channel_id].views)  # Category starter cards.
        assert await publisher.publish_pending() == (0, 0)
        assert await database.get_delivery_counts() == {"sent": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("button_index", [0, 1, 2])
@pytest.mark.parametrize("error", [
    TimeoutError("private-secret https://example.com/?token=private-token"),
    discord.NotFound(SimpleNamespace(status=404, reason="Not Found"),
                     {"code": 10062, "message": "private-secret"}),
])
async def test_response_failure_reaches_operator_without_tokens_or_replaying(config_factory, error, button_index):
    router, _ = setup_logs(config_factory)
    router.config.discord_alert_user_id = 261567689770795009
    handler = DiscordErrorAlerts(router)
    logger.addHandler(handler)
    interaction = interaction_for(discord.Embed(url=URL))
    interaction.response.send_message.side_effect = error
    if button_index:
        interaction.id = 999
        interaction.message.author = SimpleNamespace(id=42)
        interaction.response.defer = AsyncMock()
        interaction.followup = SimpleNamespace(send=interaction.response.send_message)
        async def history(**options):
            if button_index == 2:
                yield SimpleNamespace(author=SimpleNamespace(id=42), embeds=[discord.Embed(url=URL)])
                raise error
            if False:
                yield None
        interaction.channel = SimpleNamespace(history=history)
    view = JobCardActions()
    try:
        with capture_error_logs() as failures:
            # Exercise discord.py's callback exception path, including on_error.
            interaction.data = {"custom_id": COPY_LINK_CUSTOM_ID, "component_type": 2}
            await view._scheduled_task(view.children[min(button_index, 1)], interaction)
    finally:
        logger.removeHandler(handler)
    if button_index == 2:
        interaction.response.send_message.assert_not_awaited()
    else:
        interaction.response.send_message.assert_awaited_once()
    assert len(failures) == 1
    reporter = ScrapeStatusReporter(router.config, log_threads=router)
    reporter.bind_client(router.client)
    await reporter.report(feed_group="core", elapsed_seconds=1, stats=SimpleNamespace(failure_details=failures))
    thread = await router.thread_for("core")
    rendered = str(thread.sent[-1].to_dict())
    attachment = thread.files[-1].decode()
    for section in ("Operation:", "Observed:", "Metrics:", "Expected:", "Impact:", "Next:", "Cause:"):
        assert section in rendered
    for evidence in ("channel=111", "message=777", f"response_attempts={0 if button_index == 2 else 1}", "operation=", "unavailable",
                     "receipts and subscriber notifications remain unchanged", "no automatic replay"):
        assert evidence in attachment
    for secret in ("private-secret", "private-token", URL, "Signature"):
        assert secret not in attachment + rendered
    assert thread.contents[-1] == "<@261567689770795009>"
    if isinstance(error, discord.HTTPException):
        assert "HTTP 404" in attachment and "discord_code=10062" in attachment


@pytest.mark.asyncio
@pytest.mark.parametrize("long", [False, True])
async def test_copy_below_reads_only_later_same_author_cards_in_order(long):
    interaction = interaction_for(discord.Embed(url=URL))
    interaction.id = 999
    interaction.message.author = SimpleNamespace(id=42)
    interaction.response.defer = AsyncMock()
    interaction.followup = SimpleNamespace(send=AsyncMock())
    next_url = URL + ("x" * 2000 if long else "2")

    async def history(**options):
        assert options == dict(limit=None, after=interaction.message, before=discord.Object(id=999), oldest_first=True)
        for author, embeds in [(17, [discord.Embed(url='https://other.example')]),
                                (42, []), (42, [discord.Embed(url=next_url)])]:
            yield SimpleNamespace(author=SimpleNamespace(id=author), embeds=embeds)

    interaction.channel = SimpleNamespace(history=history)
    captured = []

    async def respond(content, **options):
        assert options['ephemeral'] is True
        assert options['allowed_mentions'].to_dict() == {'parse': []}
        captured.append(options['file'].fp.read().decode() if 'file' in options else content)

    interaction.followup.send.side_effect = respond
    await JobCardActions().children[1].callback(interaction)
    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    assert URL + '\n' + next_url in captured[0]
    assert 'other.example' not in captured[0]


@pytest.mark.asyncio
async def test_copy_below_failure_never_returns_partial_links():
    interaction = interaction_for(discord.Embed(url=URL))
    interaction.id = 999
    interaction.message.author = SimpleNamespace(id=42)
    interaction.response.defer = AsyncMock()
    interaction.followup = SimpleNamespace(send=AsyncMock())

    async def history(**options):
        yield SimpleNamespace(author=SimpleNamespace(id=42), embeds=[discord.Embed(url=URL)])
        raise TimeoutError('secret')

    interaction.channel = SimpleNamespace(history=history)
    with pytest.raises(TimeoutError):
        await JobCardActions().children[1].callback(interaction)
    interaction.followup.send.assert_not_awaited()
