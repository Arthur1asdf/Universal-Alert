from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
import pytest_asyncio
import psycopg
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from job_bot.database import Database
from job_bot.error_alerts import DiscordErrorAlerts, capture_error_logs
from job_bot.feed_publisher import TrackChannelPublisher
from job_bot.models import CanonicalJob
from job_bot.reaction_notifications import COMPANY_EMOJIS, MAPPING_PATH, NotificationSetupError, ReactionNotifications, load_notification_panels
from job_bot.scrape_status import ScrapeStatusReporter
from test_feed_publisher_mvp import FakeChannel, FakeClient, FakeMessage, _create_pending_delivery
from test_log_threads import setup_logs
from test_schema_cleanup import cleanup_postgres_url  # noqa: F401


class Reaction:
    def __init__(self, emoji, users=(), bursts=()):
        self.emoji, self.me = emoji, True
        self.members = {0: set(users), 1: set(bursts)}
        self.error = None

    @property
    def normal_count(self):
        return len(self.members[0]) + 1

    @property
    def burst_count(self):
        return len(self.members[1])

    def users(self, *, limit, type):
        assert limit is None
        async def generate():
            if self.error:
                raise self.error
            yield SimpleNamespace(id=42, bot=True)
            for user_id in self.members[type.value]:
                yield SimpleNamespace(id=user_id, bot=False)
        return generate()


class PanelMessage(FakeMessage):
    async def edit(self, *, embed, allowed_mentions):
        assert allowed_mentions.to_dict() == discord.AllowedMentions.none().to_dict()
        self.embeds = [embed]
        return self

    async def add_reaction(self, emoji):
        match = next((reaction for reaction in self.reactions if reaction.emoji == emoji), None)
        if match:
            match.me = True
        else:
            assert len(self.reactions) < 20
            self.reactions.append(Reaction(emoji))

    async def remove_reaction(self, emoji, member):
        assert member.id == 42
        reaction = next(r for r in self.reactions if r.emoji == emoji)
        assert reaction.normal_count + reaction.burst_count == 1
        self.reactions.remove(reaction)

    async def clear_reaction(self, emoji):
        self.reactions = [r for r in self.reactions if r.emoji != emoji]


class PanelChannel(FakeChannel):
    def __init__(self):
        super().__init__([], channel_id=555)
        self.permissions.add_reactions = True
        self.timeout_after_send = False

    async def send(self, **kwargs):
        message = await super().send(**kwargs)
        message.__class__ = PanelMessage
        message.reactions = []
        if self.timeout_after_send:
            self.timeout_after_send = False
            raise asyncio.TimeoutError("token=private-secret")
        return message


@pytest_asyncio.fixture
async def notifications(config_factory):
    config = config_factory()
    config.discord_notification_channel_id = 555
    config.consolidated_internship_channel_id = 333
    config.consolidated_new_grad_channel_id = 444
    database = Database(config.sqlite_db_path)
    await database.initialize()
    channel = PanelChannel()
    manager = ReactionNotifications(config, database)
    manager.client = FakeClient({555: channel})
    await manager.synchronize()
    assert manager._ready
    yield manager, database, channel
    await database.close()


def job(track="internship", company="IBM", sources=()):
    return CanonicalJob(
        id=1, track=track, title="Software Engineer Intern", company=company,
        location="New York, NY", canonical_url="https://example.com/job", summary="", season_term=None,
        employment_type=None, remote_status="onsite", status="active", normalized_company=company.lower(),
        normalized_title="software engineer intern", normalized_locations=[], source_names=list(sources),
        provenance_tags=[], first_seen=datetime.now(UTC), last_seen=datetime.now(UTC),
    )


@pytest.mark.parametrize("invalid", [
    "version", "panels", "panel_key", "panel_order", "options", "overflow", "duplicate_emoji",
    "duplicate_company", "missing_company", "missing_category", "wrong_section", "missing_label", "bad_key",
])
def test_invalid_json_mappings_are_rejected(monkeypatch, tmp_path, invalid):
    mapping = json.loads(MAPPING_PATH.read_text())
    panels = mapping["panels"]
    if invalid == "version":
        mapping["version"] = 2
    elif invalid == "panels":
        mapping["panels"] = None
    elif invalid == "panel_key":
        panels[2]["key"] = panels[3]["key"]
    elif invalid == "panel_order":
        panels[0], panels[1] = panels[1], panels[0]
    elif invalid == "options":
        panels[2]["options"] = {}
    elif invalid == "overflow":
        panels[2]["options"].append(panels[2]["options"][0])
    elif invalid == "duplicate_emoji":
        panels[2]["options"][1]["emoji"] = panels[2]["options"][0]["emoji"]
    elif invalid == "duplicate_company":
        panels[3]["options"][0]["key"] = panels[2]["options"][0]["key"]
    elif invalid == "missing_company":
        panels[2]["options"].pop()
    elif invalid == "missing_category":
        panels[1]["options"].pop()
    elif invalid == "wrong_section":
        panels[2]["options"][0]["section"] = "track"
    elif invalid == "missing_label":
        panels[2]["options"][0].pop("label")
    elif invalid == "bad_key":
        panels[2]["options"][0]["key"] = "private value"
    mapping_path = tmp_path / "mappings.json"
    mapping_path.write_text(json.dumps(mapping))
    monkeypatch.setattr("job_bot.reaction_notifications.MAPPING_PATH", mapping_path)
    with pytest.raises(NotificationSetupError):
        load_notification_panels()


@pytest.mark.parametrize("emoji", ["🛍️", "🛍", "✅", "A", "1️⃣", "🇦🇧", "<:logo:123>"])
def test_company_choices_require_single_letter_emojis(monkeypatch, tmp_path, emoji):
    mapping = json.loads(MAPPING_PATH.read_text())
    mapping["panels"][2]["options"][0]["emoji"] = emoji
    path = tmp_path / "mappings.json"
    path.write_text(json.dumps(mapping))
    monkeypatch.setattr("job_bot.reaction_notifications.MAPPING_PATH", path)
    with pytest.raises(NotificationSetupError, match="alphabet letter"):
        load_notification_panels()


@pytest.mark.parametrize("removed", ["🛍️", [None], [""], ["🇦"], ["🛍", "🛍️"], ["x" * 65]])
def test_removed_emoji_metadata_is_validated(monkeypatch, tmp_path, removed):
    mapping = json.loads(MAPPING_PATH.read_text())
    mapping["panels"][3]["removed_emojis"] = removed
    path = tmp_path / "mappings.json"
    path.write_text(json.dumps(mapping))
    monkeypatch.setattr("job_bot.reaction_notifications.MAPPING_PATH", path)
    with pytest.raises(NotificationSetupError, match="removed"):
        load_notification_panels()


def old_shopify_panel(manager, channel, *, emoji="🛍️", users=(), bursts=()):
    message_id, option = find_option(manager, "company", "shopify")
    assert option["emoji"] == "🇹"
    message = next(m for m in channel.messages if m.id == message_id)
    message.reactions = [r for r in message.reactions if r.emoji != "🇹"]
    message.reactions.append(Reaction(emoji, users, bursts))
    message.embeds[0].description = message.embeds[0].description.replace("🇹 — Shopify", emoji + " — Shopify")
    return message


@pytest.mark.asyncio
async def test_company_panels_sort_letters_without_reassigning_subscriptions(notifications, monkeypatch, tmp_path):
    manager, _, channel = notifications
    mapping = json.loads(MAPPING_PATH.read_text())
    original = mapping["panels"]
    for panel in original[2:]:
        panel["options"].reverse()
    path = tmp_path / "shuffled-mappings.json"
    path.write_text(json.dumps(mapping))
    monkeypatch.setattr("job_bot.reaction_notifications.MAPPING_PATH", path)
    loaded = load_notification_panels()
    assert loaded[:2] == original[:2]
    for panel in loaded[2:]:
        assert panel["options"] == sorted(panel["options"], key=lambda option: option["emoji"])
    for panel in original[2:]:
        message = next(m for m in channel.messages if m.embeds[0].footer.text == manager._marker(panel["key"]))
        expected = sorted(panel["options"], key=lambda option: option["emoji"])
        lines = message.embeds[0].description.splitlines()
        assert [line.split(" — ")[0] for line in lines if " — " in line] == [o["emoji"] for o in expected]
        assert [r.emoji for r in message.reactions] == [o["emoji"] for o in expected]
        for option in panel["options"]:
            assert find_option(manager, "company", option["key"])[1] == option

    await subscribe(manager, company="stripe")
    message_id, _ = find_option(manager, "company", "stripe")
    message = next(m for m in channel.messages if m.id == message_id)
    message.reactions.reverse()  # Existing Discord reaction order need not match the card.
    existing_order = [r.emoji for r in message.reactions]
    message.embeds[0].description = "Old unsorted card"
    await manager.synchronize()
    assert manager._ready
    assert [r.emoji for r in message.reactions] == existing_order
    description = message.embeds[0].description
    assert description.index("🇲 — Stripe") < description.index("🇳 — Skydio")
    assert await manager._recipients(job(company="Stripe"), "swe", 123) == {100}


@pytest.mark.asyncio
@pytest.mark.parametrize("has_subscribers", [False, True])
async def test_page_three_replaces_y_z_with_s_t_on_full_card(notifications, has_subscribers):
    manager, database, channel = notifications
    await subscribe(manager, user_id=103, company="stripe")
    if has_subscribers:
        await subscribe(manager, company="verizon")
        await subscribe(manager, user_id=101, company="datadog")
        await react(manager, "company", "datadog", user_id=102, burst=True)
    message_id, verizon = find_option(manager, "company", "verizon")
    assert verizon["emoji"] == "🇸"
    assert find_option(manager, "company", "datadog") == (
        message_id, {"emoji": "🇹", "section": "company", "key": "datadog", "label": "Datadog"})
    message = next(m for m in channel.messages if m.id == message_id)
    original_ids = [m.id for m in channel.messages]
    for reaction in message.reactions:
        reaction.emoji = {"🇸": "🇾", "🇹": "🇿"}.get(reaction.emoji, reaction.emoji)
    assert len(message.reactions) == 20
    message.embeds[0].description = "Legacy Y/Z card"
    channel.permissions.manage_messages = has_subscribers
    if not has_subscribers:
        message.clear_reaction = AsyncMock(side_effect=AssertionError("own seed needs no moderator permission"))
    for _ in range(2):
        await manager.synchronize()
        assert manager._ready
        assert [m.id for m in channel.messages] == original_ids
        assert [r.emoji for r in message.reactions] == list(COMPANY_EMOJIS[:20])
        lines = message.embeds[0].description.splitlines()
        assert [line.split(" — ")[0] for line in lines if " — " in line] == list(COMPANY_EMOJIS[:20])
        assert await manager._recipients(job(company="Stripe"), "swe", 123) == {103}
        assert await database.notification_recipients(555, "internship", "swe", ["verizon", "datadog"]) == set()
    await subscribe(manager, company="verizon")
    await subscribe(manager, user_id=101, company="datadog")
    assert await manager._recipients(job(company="Verizon"), "swe", 123) == {100}
    assert await manager._recipients(job(company="Datadog"), "swe", 123) == {101}


@pytest.mark.asyncio
@pytest.mark.parametrize("emoji", ["🛍️", "🛍"])
async def test_shopify_bag_is_replaced_in_place_without_moving_other_choices(notifications, emoji):
    manager, _, channel = notifications
    await subscribe(manager, company="f5")
    await subscribe(manager, user_id=101, company="cisco")
    message = old_shopify_panel(manager, channel, emoji=emoji)
    original_ids = [m.id for m in channel.messages]
    message.clear_reaction = AsyncMock(side_effect=AssertionError("own seed needs no moderator permission"))
    for _ in range(2):
        await manager.synchronize()
        assert manager._ready
        assert [m.id for m in channel.messages] == original_ids
        assert [r.emoji for r in message.reactions] == list(COMPANY_EMOJIS[:20])
        assert "🇹 — Shopify" in message.embeds[0].description and "🛍" not in message.embeds[0].description
        assert await manager._recipients(job(company="F5"), "swe", 123) == {100}
        assert await manager._recipients(job(company="Cisco"), "swe", 123) == {101}
    assert find_option(manager, "company", "f5")[1]["emoji"] == "🇷"
    assert find_option(manager, "company", "cisco")[1]["emoji"] == "🇸"
    await subscribe(manager, company="shopify")
    assert await manager._recipients(job(company="Shopify"), "swe", 123) == {100}


@pytest.mark.asyncio
async def test_explicitly_removed_user_reactions_require_reselecting_the_new_letter(notifications):
    manager, database, channel = notifications
    await subscribe(manager, company="shopify")
    old_shopify_panel(manager, channel, users={100}, bursts={101})
    channel.permissions.manage_messages = True
    await manager.synchronize()
    assert manager._ready
    assert await database.notification_recipients(555, "internship", "swe", ["shopify"]) == set()
    await react(manager, "company", "shopify")
    assert await manager._recipients(job(company="Shopify"), "swe", 123) == {100}


@pytest.mark.asyncio
async def test_json_and_discord_recover_without_any_panel_table(notifications):
    manager, database, channel = notifications
    await subscribe(manager)
    expected = {message.id for message in channel.messages}
    tables = {row["name"] for row in database._connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "notification_panels" not in tables
    await database.replace_notification_preferences(555, set())
    restarted = ReactionNotifications(manager.config, database)
    restarted.client = manager.client
    await restarted.synchronize()
    assert restarted._ready
    assert {message.id for message in channel.messages} == expected
    assert await restarted._recipients(job(), "swe", 123) == {100}


@pytest.mark.asyncio
async def test_unmapped_existing_message_is_not_reinterpreted(notifications):
    manager, _, channel = notifications
    embed = discord.Embed(title="Old company page")
    embed.set_footer(text=manager._marker("companies-99"))
    await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    before = [message.embeds[0].to_dict() for message in channel.messages]
    await manager.synchronize()
    assert not manager._ready
    assert [message.embeds[0].to_dict() for message in channel.messages] == before


def find_option(manager, section, key):
    return next((message_id, option) for message_id, options in manager._messages.items()
                for option in options if option["section"] == section and option["key"] == key)


async def react(manager, section, key, user_id=100, *, added=True, burst=False):
    message_id, option = find_option(manager, section, key)
    message = next(message for message in manager.client.get_channel(555).messages if message.id == message_id)
    reaction = next(reaction for reaction in message.reactions if reaction.emoji == option["emoji"])
    if added:
        reaction.members[int(burst)].add(user_id)
    else:
        reaction.members[int(burst)].discard(user_id)
    payload = SimpleNamespace(channel_id=555, message_id=message_id, user_id=user_id, emoji=option["emoji"],
                              guild_id=123, member=SimpleNamespace(bot=False), burst=burst)
    await manager.reaction_event(payload, added=added)


async def subscribe(manager, user_id=100, *, track="internship", category="swe", company="ibm"):
    for section, key in (("track", track), ("category", category), ("company", company)):
        await react(manager, section, key, user_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("bot_seed_missing", [False, True])
async def test_seeded_panels_sync_without_add_reactions_permission(notifications, bot_seed_missing, caplog):
    manager, database, channel = notifications
    await subscribe(manager)
    await subscribe(manager, user_id=101)
    message_id, option = find_option(manager, "company", "ibm")
    message = next(m for m in channel.messages if m.id == message_id)
    reaction = next(r for r in message.reactions if r.emoji == option["emoji"])
    reaction.members[0].remove(101)  # Offline removal must supersede saved preferences.
    reaction.me = not bot_seed_missing
    channel.permissions.add_reactions = False
    original_ids = [m.id for m in channel.messages]
    for panel in channel.messages:
        panel.add_reaction = AsyncMock(wraps=panel.add_reaction)
    restarted = ReactionNotifications(manager.config, database)
    restarted.client = manager.client
    with caplog.at_level("ERROR", logger="ReactionNotifications"):
        await restarted.synchronize()
    assert not caplog.records and restarted._ready
    assert await restarted._recipients(job(), "swe", 123) == {100}
    assert [m.id for m in channel.messages] == original_ids
    if bot_seed_missing:
        message.add_reaction.assert_awaited_once_with(option["emoji"])
    else:
        message.add_reaction.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("permission", ["view_channel", "send_messages", "embed_links", "read_message_history"])
async def test_seeded_panels_still_require_base_permissions(notifications, permission, caplog):
    manager, database, channel = notifications
    await subscribe(manager)
    setattr(channel.permissions, permission, False)
    await manager.synchronize()
    assert not manager._ready
    assert permission in caplog.text and "phase=check permissions" in caplog.text
    assert await manager._recipients(job(), "swe", 123) == set()
    assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == {100}


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["emoji", "panel", "all_panels"])
async def test_missing_seeds_fail_before_panel_writes_and_recover(notifications, missing, caplog):
    manager, database, channel = notifications
    await subscribe(manager)
    if missing == "emoji":
        channel.messages[-1].reactions.pop()
    elif missing == "panel":
        channel.messages.pop()
    else:
        channel.messages.clear()
    channel.permissions.add_reactions = False
    channel.send = AsyncMock(wraps=channel.send)
    for panel in channel.messages:
        panel.edit = AsyncMock(wraps=panel.edit)
        panel.add_reaction = AsyncMock(wraps=panel.add_reaction)
    with caplog.at_level("ERROR", logger="ReactionNotifications"):
        await manager.synchronize()
    assert len(caplog.records) == 1 and not manager._ready
    assert await manager._recipients(job(), "swe", 123) == set()
    assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == {100}
    channel.send.assert_not_awaited()
    for panel in channel.messages:
        panel.edit.assert_not_awaited()
        panel.add_reaction.assert_not_awaited()
    channel.permissions.add_reactions = True
    await manager.synchronize()
    assert manager._ready
    assert await manager._recipients(job(), "swe", 123) == (set() if missing == "all_panels" else {100})


@pytest.mark.asyncio
@pytest.mark.parametrize("mask", range(8))
async def test_all_three_sections_are_required(notifications, mask):
    manager, _, _ = notifications
    for bit, (section, key) in enumerate((("track", "internship"), ("category", "swe"), ("company", "ibm"))):
        if mask & (1 << bit):
            await react(manager, section, key)
    assert await manager._recipients(job(), "swe", 123) == ({100} if mask == 7 else set())
    assert await manager._recipients(job(), "hardware", 123) == set()
    assert await manager._recipients(job("new_grad"), "swe", 123) == set()
    assert await manager._recipients(job(company="Microsoft"), "swe", 123) == set()
    assert await manager._recipients(job(), "swe", 999) == set()


@pytest.mark.asyncio
async def test_multi_track_all_threads_and_exact_company_matching(notifications):
    manager, _, _ = notifications
    await subscribe(manager, category="all")
    await react(manager, "track", "new_grad")
    await react(manager, "category", "swe")
    for track in ("internship", "new_grad"):
        assert await manager._recipients(job(track), "hardware", 123) == {100}
        assert await manager._recipients(job(track), "swe", 123) == {100}
    await react(manager, "company", "hrt")
    assert await manager._recipients(job(company="Hudson River Trading (HRT)"), "quant", 123) == {100}
    assert await manager._recipients(job(company="HRT"), "quant", 123) == {100}
    assert await manager._recipients(job(company="Unrelated IBM Recruiter"), "swe", 123) == set()
    await react(manager, "category", "all", added=False)
    assert await manager._recipients(job(), "hardware", 123) == set()
    assert await manager._recipients(job(), "swe", 123) == {100}


@pytest.mark.asyncio
async def test_panels_cover_registry_and_stay_stable_after_catalog_changes(notifications, monkeypatch, tmp_path):
    from job_bot.reaction_notifications import COMPANY_SOURCE_REGISTRY
    manager, _, channel = notifications
    before = load_notification_panels()
    companies = {option["key"] for panel in before for option in panel["options"] if option["section"] == "company"}
    assert companies == COMPANY_SOURCE_REGISTRY.keys()
    assert all(len(panel["options"]) <= 20 for panel in before)
    assert channel.messages[0].embeds[0].title.startswith("1")
    assert channel.messages[1].embeds[0].title.startswith("2")
    assert all(message.embeds[0].title.startswith("3") for message in channel.messages[2:])
    assert all(len(message.embeds[0]) < 6000 for message in channel.messages)
    assert all(mention.to_dict() == discord.AllowedMentions.none().to_dict() for mention in channel.allowed_mentions)
    slot = find_option(manager, "company", "ibm")
    await subscribe(manager)
    registry = dict(COMPANY_SOURCE_REGISTRY)
    registry["aaa"] = SimpleNamespace(company_name="AAA New Company", source_id="company_api_aaa")
    registry.pop("microsoft")
    monkeypatch.setattr("job_bot.reaction_notifications.COMPANY_SOURCE_REGISTRY", registry)
    if len(before[-1]["options"]) == 20:
        before.append({"key": f"companies-{len(before) - 1}", "options": []})
    used = {option["emoji"] for option in before[-1]["options"]}
    emoji = next(emoji for emoji in COMPANY_EMOJIS if emoji not in used)
    before[-1]["options"].append({"emoji": emoji, "section": "company", "key": "aaa", "label": "AAA New Company"})
    mapping_path = tmp_path / "mappings.json"
    mapping_path.write_text(json.dumps({"version": 1, "panels": before}))
    monkeypatch.setattr("job_bot.reaction_notifications.MAPPING_PATH", mapping_path)
    await manager.synchronize()
    assert find_option(manager, "company", "ibm") == slot
    assert await manager._recipients(job(), "swe", 123) == {100}
    assert await manager._recipients(job(company="Microsoft"), "swe", 123) == set()
    assert "no longer directly scraped" in str([message.embeds[0].description for message in channel.messages])
    size = len(channel.messages)
    await manager.synchronize()
    assert len(channel.messages) == size
    assert find_option(manager, "company", "aaa")


@pytest.mark.asyncio
async def test_restarts_reconcile_offline_removals_and_persist_selections(notifications):
    manager, database, channel = notifications
    await subscribe(manager)
    reopened = Database(database.dsn_or_path)
    try:
        await reopened.initialize()
        assert await reopened.notification_recipients(555, "internship", "swe", ["ibm"]) == {100}
        restarted = ReactionNotifications(manager.config, reopened)
        restarted.client = manager.client
        assert await restarted._recipients(job(), "swe", 123) == set()
        message_id, option = find_option(manager, "company", "ibm")
        message = next(message for message in channel.messages if message.id == message_id)
        next(reaction for reaction in message.reactions if reaction.emoji == option["emoji"]).members[0].clear()
        await restarted.synchronize()
        assert restarted._ready
        assert await restarted._recipients(job(), "swe", 123) == set()
        assert await reopened.notification_recipients(555, "internship", "swe", ["ibm"]) == set()
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_normal_and_super_reactions_remove_independently_and_clear(notifications):
    manager, database, _ = notifications
    await subscribe(manager)
    await react(manager, "company", "ibm", burst=True)
    await react(manager, "company", "ibm", added=False)
    assert await manager._recipients(job(), "swe", 123) == {100}
    await manager.synchronize()
    assert await manager._recipients(job(), "swe", 123) == {100}
    message_id, option = find_option(manager, "company", "ibm")
    await manager.reaction_event(SimpleNamespace(channel_id=555, message_id=message_id, emoji=option["emoji"]))
    assert await manager._recipients(job(), "swe", 123) == set()
    await react(manager, "company", "ibm")
    message_id, _ = find_option(manager, "track", "internship")
    await manager.reaction_event(SimpleNamespace(channel_id=555, message_id=message_id))
    assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == set()


@pytest.mark.asyncio
async def test_wrong_channel_unknown_emoji_and_bots_are_ignored(notifications):
    manager, _, _ = notifications
    message_id, option = find_option(manager, "track", "internship")
    base = dict(channel_id=555, message_id=message_id, emoji=option["emoji"], user_id=100, member=None)
    for changes in ({"channel_id": 999}, {"message_id": 999999}, {"emoji": "🍕"}, {"user_id": 42},
                    {"member": SimpleNamespace(bot=True)}):
        await manager.reaction_event(SimpleNamespace(**(base | changes)), added=True)
    await react(manager, "category", "all")
    await react(manager, "company", "ibm")
    assert await manager._recipients(job(), "swe", 123) == set()


@pytest.mark.asyncio
async def test_deleted_panel_fails_closed_and_recreation_drops_old_choices(notifications):
    manager, _, channel = notifications
    await subscribe(manager)
    message_id, _ = find_option(manager, "track", "internship")
    channel.messages = [message for message in channel.messages if message.id != message_id]
    manager.deleted(555, {message_id})
    assert await manager._recipients(job(), "swe", 123) == set()
    await manager.synchronize()
    assert manager._ready
    assert await manager._recipients(job(), "swe", 123) == set()
    await react(manager, "track", "internship")
    assert await manager._recipients(job(), "swe", 123) == {100}


@pytest.mark.asyncio
async def test_interrupted_panel_send_recovers_without_duplicate_or_remapping(notifications):
    manager, _, channel = notifications
    channel.messages.clear()
    channel.timeout_after_send = True
    await manager.synchronize()
    assert not manager._ready
    accepted = channel.messages[0].id
    await manager.synchronize()
    assert manager._ready
    assert channel.messages[0].id == accepted
    assert len({message.embeds[0].footer.text for message in channel.messages}) == len(channel.messages)


@pytest.mark.asyncio
async def test_mapping_loss_and_partial_snapshot_cannot_enable_stale_pings(notifications, monkeypatch, tmp_path):
    manager, database, channel = notifications
    await subscribe(manager)
    channel.messages[-1].reactions[-1].members[0].add(999)
    channel.messages[-1].reactions[-1].error = RuntimeError("private-user-data")
    await manager.synchronize()
    assert not manager._ready
    assert await manager._recipients(job(), "swe", 123) == set()
    assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == {100}
    channel.messages[-1].reactions[-1].error = None
    monkeypatch.setattr("job_bot.reaction_notifications.MAPPING_PATH", tmp_path / "missing.json")
    before = [message.embeds[0].to_dict() for message in channel.messages]
    await manager.synchronize()
    assert not manager._ready
    assert [message.embeds[0].to_dict() for message in channel.messages] == before
    assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == {100}


@pytest.mark.asyncio
async def test_failed_snapshot_transaction_rolls_back_and_is_channel_scoped(notifications):
    _, database, _ = notifications
    selections = {(100, "track", "internship", 0), (100, "category", "swe", 0), (100, "company", "ibm", 0)}
    await database.replace_notification_preferences(555, selections)
    await database.replace_notification_preferences(777, selections)
    with pytest.raises(sqlite3.IntegrityError):
        await database.replace_notification_preferences(555, {(100, "invalid-section", "ibm", 0)})
    assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == {100}
    await database.replace_notification_preferences(555, set())
    assert await database.notification_recipients(777, "internship", "swe", ["ibm"]) == {100}


@pytest.mark.asyncio
async def test_pings_are_bounded_explicit_and_do_not_repeat_for_duplicate_choices(notifications):
    manager, database, _ = notifications
    users = set(range(100000000000000000, 100000000000000123))
    selections = {(user, section, key, 0) for user in users for section, key in
                  (("track", "internship"), ("category", "all"), ("category", "swe"), ("company", "ibm"))}
    await database.replace_notification_preferences(555, selections)
    thread = FakeChannel([], channel_id=888)
    thread.parent_id = 333
    await manager.notify(job=replace(job(), title="@everyone <@&555>"), category="swe", thread=thread, message_id=987)
    assert len(thread.contents) == 3
    pinged = []
    for content, mentions in zip(thread.contents, thread.allowed_mentions):
        assert len(content) <= 2000
        assert "https://discord.com/channels/123/888/987" in content
        assert not mentions.everyone and not mentions.roles and not mentions.replied_user
        assert len(mentions.users) <= 50
        pinged.extend(user.id for user in mentions.users)
    assert set(pinged) == users and len(pinged) == len(users)
    empty = FakeChannel([], channel_id=999)
    empty.parent_id = 333
    await manager.notify(job=job(company="Unknown"), category="swe", thread=empty, message_id=987)
    assert not empty.contents


@pytest.mark.asyncio
async def test_reaction_during_synchronization_and_disconnect_are_not_lost(notifications):
    manager, database, _ = notifications
    await subscribe(manager)
    started, release = asyncio.Event(), asyncio.Event()
    save = database.replace_notification_preferences
    async def paused_save(*args):
        started.set()
        await release.wait()
        await save(*args)
    database.replace_notification_preferences = paused_save
    sync = asyncio.create_task(manager.synchronize())
    await started.wait()
    removal = asyncio.create_task(react(manager, "company", "ibm", added=False))
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(sync, removal)
    assert await manager._recipients(job(), "swe", 123) == set()
    started.clear()
    release.clear()
    sync = asyncio.create_task(manager.synchronize())
    await started.wait()
    manager.invalidate()
    release.set()
    await sync
    assert not manager._ready


@pytest.mark.asyncio
async def test_only_consolidated_matching_thread_gets_pings_after_real_publish(notifications):
    manager, database, panel = notifications
    config = manager.config
    await subscribe(manager)
    await _create_pending_delivery(database, track="internship", channel_id=111, source_id="company_api_ibm")
    # The existing helper uses Example Corp; direct source identity must match IBM.
    primary, consolidated = FakeChannel([], channel_id=111), FakeChannel([], channel_id=333)
    publisher = TrackChannelPublisher(config, database)
    publisher.bind_client(FakeClient({111: primary, 333: consolidated, 555: panel}))
    await publisher.notifications.synchronize()
    assert await publisher.publish_pending() == (1, 0)
    thread = consolidated.messages[0].thread
    assert primary.contents == [None]
    assert thread.contents == ["<@100>"]
    assert thread.sent[0].title == "Software Engineer Intern"
    assert [user.id for user in thread.allowed_mentions[0].users] == [100]
    assert not thread.allowed_mentions[0].everyone and not thread.allowed_mentions[0].roles
    assert await database.pending_subscriber_notifications(manager._queue_scope) == []
    assert await publisher.publish_pending() == (0, 0)
    assert len(thread.contents) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("offline_removal", [False, True])
async def test_published_job_notification_survives_restart_and_rechecks_offline_choices(notifications, offline_removal):
    manager, database, panel = notifications
    await subscribe(manager)
    await _create_pending_delivery(database, track="internship", channel_id=111, source_id="company_api_ibm")
    primary, consolidated = FakeChannel([], channel_id=111), FakeChannel([], channel_id=333)
    client = FakeClient({111: primary, 333: consolidated, 555: panel})
    publisher = TrackChannelPublisher(manager.config, database)
    publisher.bind_client(client)  # Startup/reconnect: subscriptions are not ready.
    assert await publisher.publish_pending() == (1, 0)
    thread = consolidated.messages[0].thread
    client.channels[thread.id] = thread
    assert thread.contents == [None]
    assert len(await database.pending_subscriber_notifications(manager._queue_scope)) == 1
    if offline_removal:
        manager.invalidate()
        await react(manager, "company", "ibm", added=False)

    reopened = Database(manager.config.sqlite_db_path)
    try:
        restarted = ReactionNotifications(manager.config, reopened)
        restarted.client = client
        await restarted.synchronize()
        assert len(thread.contents) == (1 if offline_removal else 2)
        if not offline_removal:
            assert thread.contents[-1].startswith("<@100>")
        assert await reopened.pending_subscriber_notifications(manager._queue_scope) == []
        await restarted.notify(job=job(), category="swe", thread=thread, message_id=1000)
        await restarted.synchronize()
        assert len(thread.contents) == (1 if offline_removal else 2)
        assert await publisher.publish_pending() == (0, 0)
        assert len(primary.contents) == 1
    finally:
        await reopened.close()


def notification_thread(manager):
    thread = FakeChannel([], channel_id=888)
    thread.parent_id = 333
    manager.client.channels[thread.id] = thread
    return thread


@pytest.mark.asyncio
async def test_disconnect_during_snapshot_defers_job_until_valid_resync(notifications, monkeypatch, caplog):
    caplog.set_level("INFO", logger="ReactionNotifications")
    manager, database, _ = notifications
    await subscribe(manager)
    thread = notification_thread(manager)
    started, release = asyncio.Event(), asyncio.Event()
    save = database.replace_notification_preferences

    async def interrupted_snapshot(*args):
        started.set()
        await release.wait()
        await save(*args)

    monkeypatch.setattr(database, "replace_notification_preferences", interrupted_snapshot)
    sync = asyncio.create_task(manager.synchronize())
    await started.wait()
    manager.invalidate()
    await manager.notify(job=job(), category="swe", thread=thread, message_id=987)
    release.set()
    await sync
    assert not manager._ready and not thread.contents
    assert "reason=subscriptions_unavailable" in caplog.text
    assert len(await database.pending_subscriber_notifications(manager._queue_scope)) == 1
    await asyncio.gather(manager.synchronize(), manager.publish_pending())
    await manager.synchronize()
    assert len(thread.contents) == 1
    assert "<@100>" in thread.contents[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("interruption", ["disconnect", "timeout", "cancel"])
async def test_interrupted_batches_resume_only_unattempted_current_recipients(notifications, interruption):
    manager, database, _ = notifications
    for user_id in range(100, 223):
        await subscribe(manager, user_id)
    thread = notification_thread(manager)
    send = thread.send

    async def interrupted_send(**kwargs):
        result = await send(**kwargs)  # Discord may accept a send before a timeout/cancel.
        manager.invalidate()
        if interruption == "timeout":
            raise TimeoutError("private-secret")
        if interruption == "cancel":
            raise asyncio.CancelledError()
        return result

    thread.send = interrupted_send
    if interruption == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await manager.notify(job=job(), category="swe", thread=thread, message_id=987)
    else:
        await manager.notify(job=job(), category="swe", thread=thread, message_id=987)
    assert len(thread.contents) == 1
    await react(manager, "company", "ibm", user_id=150, added=False)
    await subscribe(manager, user_id=999)  # Do not broaden a partially delivered audience.
    thread.send = send
    restarted = ReactionNotifications(manager.config, database)
    restarted.client = manager.client
    await restarted.synchronize()
    await restarted.notify(job=job(), category="swe", thread=thread, message_id=987)
    pinged = [user.id for mentions in thread.allowed_mentions for user in mentions.users]
    assert len(pinged) == len(set(pinged)) == 122
    assert set(pinged) == set(range(100, 223)) - {150}
    assert await database.pending_subscriber_notifications(manager._queue_scope) == []


@pytest.mark.asyncio
async def test_disconnect_while_claiming_batch_restores_unsent_work(notifications, monkeypatch):
    manager, database, _ = notifications
    await subscribe(manager)
    thread = notification_thread(manager)
    advance = database.advance_subscriber_notification

    async def interrupted_claim(*args):
        result = await advance(*args)
        manager.invalidate()
        return result

    monkeypatch.setattr(database, "advance_subscriber_notification", interrupted_claim)
    await manager.notify(job=job(), category="swe", thread=thread, message_id=987)
    assert not thread.contents
    assert len(await database.pending_subscriber_notifications(manager._queue_scope)) == 1
    monkeypatch.setattr(database, "advance_subscriber_notification", advance)
    await manager.synchronize()
    assert len(thread.contents) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["environment", "panel", "destination", "guild"])
async def test_queued_notification_does_not_cross_configuration_boundaries(notifications, change):
    manager, database, _ = notifications
    await subscribe(manager)
    thread = notification_thread(manager)
    manager.invalidate()
    await manager.notify(job=job(), category="swe", thread=thread, message_id=987)
    changes = {"environment": {"bot_environment": "another"}, "panel": {"discord_notification_channel_id": 777},
               "destination": {"consolidated_internship_channel_id": 444}, "guild": {}}
    restarted = ReactionNotifications(replace(manager.config, **changes[change]), database)
    restarted.client = manager.client
    if change == "panel":
        panel = PanelChannel()
        panel.id = 777
        restarted.client.channels[777] = panel
    if change == "guild":
        thread.guild = SimpleNamespace(id=999)
    await restarted.synchronize()
    assert not thread.contents
    assert len(await database.pending_subscriber_notifications(manager._queue_scope)) == 1


@pytest.mark.asyncio
async def test_notification_batch_claim_rejects_stale_worker(notifications):
    manager, database, _ = notifications
    thread = notification_thread(manager)
    manager.invalidate()
    await manager.notify(job=job(), category="swe", thread=thread, message_id=987)
    [(key, payload)] = await database.pending_subscriber_notifications(manager._queue_scope)
    assert await database.advance_subscriber_notification(key, payload, None)
    assert not await database.advance_subscriber_notification(key, payload, None)
    await manager.notify(job=job(), category="swe", thread=thread, message_id=987)
    assert await database.pending_subscriber_notifications(manager._queue_scope) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["mapping", "sync", "event", "card_selection", "send", "queue", "queue_read", "checkpoint", "cleanup_permission", "cleanup_http", "seed_permission"])
async def test_real_failure_routes_render_safe_actionable_operator_reports(notifications, config_factory, route, monkeypatch, tmp_path):
    manager, database, channel = notifications
    await subscribe(manager)
    router, _ = setup_logs(config_factory)
    handler = DiscordErrorAlerts(router)
    manager.logger.addHandler(handler)
    with capture_error_logs() as errors:
        if route == "mapping":
            broken = tmp_path / "broken.json"
            broken.write_text('{"private-user-data": "private-secret", "panels": ')
            monkeypatch.setattr("job_bot.reaction_notifications.MAPPING_PATH", broken)
            await manager.synchronize()
        elif route == "sync":
            channel.messages[-1].reactions[-1].members[0].add(999)
            channel.messages[-1].reactions[-1].error = RuntimeError("private-user-data token=private-secret")
            await manager.synchronize()
        elif route == "seed_permission":
            channel.messages[-1].reactions.pop()
            channel.permissions.add_reactions = False
            await manager.synchronize()
        elif route.startswith("cleanup"):
            message = old_shopify_panel(manager, channel, users={999})
            if route == "cleanup_http":
                channel.permissions.manage_messages = True
                message.clear_reaction = AsyncMock(side_effect=RuntimeError("private-user-data token=private-secret"))
            await manager.synchronize()
            assert any(r.emoji == "🛍️" for r in message.reactions)
            assert "🛍️ — Shopify" in message.embeds[0].description
            assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == {100}
        elif route == "event":
            database.update_notification_preference = AsyncMock(side_effect=RuntimeError("private-user-data"))
            await react(manager, "company", "ibm", added=False)
        elif route == "card_selection":
            database.notification_recipients = AsyncMock(side_effect=RuntimeError("private-user-data token=private-secret"))
            content, mentions, remaining = await manager.card_mentions(
                job=job(), category="swe", thread=notification_thread(manager), content=None)
            assert content is None and remaining is None
            assert mentions.to_dict() == discord.AllowedMentions.none().to_dict()
        elif route in {"queue", "queue_read", "checkpoint"}:
            method = {"queue": "enqueue_subscriber_notification", "queue_read": "pending_subscriber_notifications",
                      "checkpoint": "advance_subscriber_notification"}[route]
            monkeypatch.setattr(database, method, AsyncMock(side_effect=RuntimeError("private-user-data token=private-secret")))
            destination = notification_thread(manager)
            await manager.notify(job=job(), category="swe", thread=destination, message_id=987)
            assert not destination.contents
        else:
            destination = FakeChannel([], channel_id=888, send_error=TimeoutError("private-user-data token=private-secret"))
            destination.parent_id = 333
            await manager.notify(job=job(), category="swe", thread=destination, message_id=987)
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
    assert "private-user-data" not in attachment and "private-secret" not in attachment
    assert "operation=" in attachment and "unavailable" in attachment
    assert thread.contents[-1] == "<@261567689770795009>"
    if route == "send":
        assert "batches_confirmed=0" in attachment and "batches_attempted=1" in attachment
        assert "not replayed" in attachment
    elif route in {"queue", "queue_read", "checkpoint"}:
        assert "persisted_state=unavailable" in attachment
        assert "unrecorded intent cannot be recovered" in attachment
        assert "60-second sweep" in attachment and "job_message=" in attachment
    else:
        assert not manager._ready and "60 seconds" in attachment
    if route == "card_selection":
        assert "without mentions" in attachment and "queues its notification" in attachment
    if route == "mapping":
        assert "notification_mappings.json" in attachment and "validate JSON mappings" in attachment
        assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == {100}
    if route == "seed_permission":
        for value in ("check reaction seeding permissions", "missing_reaction_seeds=1",
                      "add_reactions", "Grant Add Reactions", "No panel edits", "panels=companies-"):
            assert value in attachment
        assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == {100}
    if route.startswith("cleanup"):
        assert "remove retired company reaction on companies-2" in attachment
        assert "removed_reactions_observed=2" in attachment and "removed_reaction_groups=0" in attachment
        assert "Manage Messages" in attachment


def test_notification_migration_matches_runtime_schema(monkeypatch):
    migration = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("20261016_0015").module
    connection = sqlite3.connect(":memory:")
    monkeypatch.setattr(migration.op, "execute", connection.execute)
    migration.upgrade()
    assert {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")} == {
        "notification_preferences",
    }
    migration.downgrade()
    assert list(connection.execute("SELECT name FROM sqlite_master WHERE type='table'")) == []
    connection.close()


@pytest.mark.asyncio
async def test_postgres_notification_migration_persistence_and_rollback(cleanup_postgres_url):
    command.upgrade(Config("alembic.ini"), "20261003_0014")
    command.upgrade(Config("alembic.ini"), "head")
    database = Database(cleanup_postgres_url)
    user_id = 1560513991669846156
    try:
        assert database._connection.execute("SELECT to_regclass('notification_panels') AS name").fetchone()["name"] is None
        selections = {(user_id, "track", "internship", 0), (user_id, "category", "all", 0), (user_id, "company", "ibm", 1)}
        await database.replace_notification_preferences(555, selections)
        assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == {user_id}
        with pytest.raises(psycopg.errors.CheckViolation):
            await database.replace_notification_preferences(555, {(user_id, "invalid", "ibm", 0)})
        assert await database.notification_recipients(555, "internship", "hardware", ["ibm"]) == {user_id}
        await database.close()
        database = Database(cleanup_postgres_url)
        assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == {user_id}
        await database.update_notification_preference(555, user_id, "company", "ibm", 1, added=False)
        assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == set()
    finally:
        await database.close()
    command.downgrade(Config("alembic.ini"), "20261003_0014")
    with psycopg.connect(cleanup_postgres_url) as connection:
        assert connection.execute("SELECT to_regclass('notification_preferences')").fetchone() == (None,)
        assert connection.execute("SELECT to_regclass('notification_panels')").fetchone() == (None,)
        assert connection.execute("SELECT COUNT(*) FROM canonical_jobs").fetchone() == (0,)
