"""Three-section, opt-in notifications backed by Discord reactions and SQL."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path

import discord

from consolidated.categories import CATEGORY_ORDER
from job_bot.alert_details import monitor_operation
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.discord_reads import collect_discord_read, retry_discord_read
from job_bot.database import Database
from job_bot.models import AppConfig, CanonicalJob
from job_bot.utils.normalization import normalize_company_name


MAPPING_PATH = Path(__file__).with_name("notification_mappings.json")
SYNC_INTERVAL = 60
SYNC_ALERT_REPEAT_SECONDS = 900
MENTION_BATCH_SIZE = 50
COMPANY_EMOJIS = tuple(chr(code) for code in range(0x1F1E6, 0x1F200))


class NotificationSetupError(RuntimeError):
    """Only fixed, locally constructed diagnostic text; never upstream bodies."""


def load_notification_panels() -> list[dict]:
    """Validate the complete checked-in mapping before touching Discord or SQL."""
    try:
        mapping = json.loads(MAPPING_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise NotificationSetupError("notification_mappings.json is missing, unreadable or invalid JSON") from None
    if not isinstance(mapping, dict) or type(mapping.get("version")) is not int or mapping["version"] != 1:
        raise NotificationSetupError("notification_mappings.json requires version 1")
    panels = mapping.get("panels")
    if not isinstance(panels, list) or len(panels) < 3:
        raise NotificationSetupError("notification_mappings.json requires track, category and company panels")
    panel_keys, selections = set(), {"track": set(), "category": set(), "company": set()}
    for index, panel in enumerate(panels):
        if not isinstance(panel, dict) or not isinstance(panel.get("key"), str):
            raise NotificationSetupError(f"mapping panel {index + 1} requires a key")
        key = panel["key"]
        valid_key = key == ("tracks", "categories")[index] if index < 2 else re.fullmatch(r"companies-[1-9][0-9]*", key)
        if not valid_key or key in panel_keys:
            raise NotificationSetupError(f"mapping panel {index + 1} has an invalid, duplicate or out-of-order key")
        panel_keys.add(key)
        options = panel.get("options")
        if not isinstance(options, list) or not 1 <= len(options) <= 20:
            raise NotificationSetupError(f"mapping panel {index + 1} must contain 1–20 options")
        section = ("track", "category")[index] if index < 2 else "company"
        emojis = set()
        for position, option in enumerate(options):
            context = f"mapping panel {index + 1} option {position + 1}"
            if not isinstance(option, dict) or set(option) != {"emoji", "section", "key", "label"}:
                raise NotificationSetupError(f"{context} requires emoji, section, key and label")
            if not all(isinstance(value, str) and value.strip() == value and value for value in option.values()):
                raise NotificationSetupError(f"{context} values must be nonempty trimmed strings")
            if option["section"] != section or not re.fullmatch(r"[a-z][a-z0-9_]*", option["key"]):
                raise NotificationSetupError(f"{context} has an invalid section or option key")
            if len(option["emoji"]) > 64 or len(option["label"]) > 100:
                raise NotificationSetupError(f"{context} exceeds the emoji or label length limit")
            if section == "company" and option["emoji"] not in COMPANY_EMOJIS:
                raise NotificationSetupError(f"{context} requires one alphabet letter emoji (A–Z)")
            if option["emoji"] in emojis or option["key"] in selections[section]:
                raise NotificationSetupError(f"{context} duplicates an emoji on this panel or a selection across panels")
            emojis.add(option["emoji"])
            selections[section].add(option["key"])
        removed = panel.get("removed_emojis", [])
        if (not isinstance(removed, list) or len(removed) > 20
                or (removed and section != "company")
                or any(not isinstance(emoji, str) or not emoji or emoji.strip() != emoji
                       or len(emoji) > 64 for emoji in removed)):
            raise NotificationSetupError(f"mapping panel {index + 1} has invalid removed company emojis")
        normalized_removed = {emoji.replace("\ufe0f", "") for emoji in removed}
        if len(normalized_removed) != len(removed) or normalized_removed & emojis:
            raise NotificationSetupError(f"mapping panel {index + 1} reuses a removed emoji")
    if selections["track"] != {"internship", "new_grad"} or selections["category"] != {*CATEGORY_ORDER, "all"}:
        raise NotificationSetupError("mapping must include both career tracks and all supported categories exactly once")
    missing = COMPANY_SOURCE_REGISTRY.keys() - selections["company"]
    if missing:
        raise NotificationSetupError("mapping missing registered companies: " + ", ".join(sorted(missing)))
    # Display and seed new panels alphabetically without changing subscription identities.
    for panel in panels[2:]:
        panel["options"].sort(key=lambda option: option["emoji"])
    return panels


def _company_identity(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", normalize_company_name(name))


def _failure_metrics(error: Exception) -> dict:
    # SDK/database exception text can contain response bodies or query values.
    return {"error_type": type(error).__name__, "status": getattr(error, "status", "unavailable"),
            "discord_code": getattr(error, "code", None), "attempts": 1,
            "sdk_attempts": "unavailable", "timeout_total_seconds": "unavailable",
            **getattr(error, "discord_read_metrics", {})}


class ReactionNotifications:
    def __init__(self, config: AppConfig, database: Database) -> None:
        self.config, self.database = config, database
        self.client: discord.Client | None = None
        self.logger = logging.getLogger(self.__class__.__name__)
        self._lock = asyncio.Lock()
        self._sync_lock = asyncio.Lock()
        self._delivery_lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._ready = False
        self._generation = 0
        self._guild_id: int | None = None
        self._messages: dict[int, list[dict]] = {}
        self._sync_events: list[tuple] | None = None
        self._sync_outage: dict | None = None

    def _sync_failure(self, error: Exception) -> tuple[str, int, dict]:
        metrics = _failure_metrics(error)
        if not isinstance(error, discord.HTTPException) or not 500 <= error.status < 600:
            return "notification_sync_failed", logging.ERROR, metrics
        now = time.monotonic()
        if self._sync_outage is None or self._sync_outage["status"] != error.status:
            self._sync_outage = {"status": error.status, "started": now, "failures": 0, "alerted": None}
        outage = self._sync_outage
        outage["failures"] += 1
        level = logging.WARNING
        if outage["alerted"] is None or now - outage["alerted"] >= SYNC_ALERT_REPEAT_SECONDS:
            level = logging.ERROR
            outage["alerted"] = now
        metrics.update(sync_outage_failures=outage["failures"],
                       sync_outage_seconds=round(now - outage["started"], 3),
                       alert_repeat_seconds=SYNC_ALERT_REPEAT_SECONDS)
        return "notification_sync_discord_unavailable", level, metrics

    async def _recover_panels(self, channel) -> dict:
        # Only retain our panel messages, even if this channel has other history.
        existing = {}
        prefix = self._marker("")
        async for message in channel.history(limit=None, oldest_first=True):
            if message.author.id == self.client.user.id:
                for embed in message.embeds:
                    marker = embed.footer.text or ""
                    if marker.startswith(prefix):
                        existing.setdefault(marker[len(prefix):], message)
        return existing

    def invalidate(self) -> None:
        """Never use stale subscriptions after a gateway gap or deleted panel."""
        self._ready = False
        self._generation += 1
        self._wake.set()

    async def run(self) -> None:
        while True:
            await self.client.wait_until_ready()
            self._wake.clear()
            await self.synchronize()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=SYNC_INTERVAL)
            except asyncio.TimeoutError:
                pass

    def _marker(self, key: str) -> str:
        return f"jobbot:notifications:v1:{self.config.discord_notification_channel_id}:{key}"

    def _embed(self, panel: dict) -> discord.Embed:
        if panel["key"] == "tracks":
            title = "1 · Choose Intern, New Grad, or both"
            description = (
                "React below to choose your consolidated job channels.\n\n"
                "**Complete all three sections to receive pings:** choose a career track here, "
                "choose threads in section 2, and choose companies in section 3. "
                "A posting must match all three choices. **No selections = no pings.**\n"
                "Removing a reaction removes that choice. These settings control job pings in the "
                "consolidated threads; they do not change your Discord notification settings.\n\n"
            )
        elif panel["key"] == "categories":
            title = "2 · Choose your threads"
            description = (
                "Choose specific job families, or 🌐 for **All threads**. These choices apply to "
                "each career track you selected above.\n"
                "Example: Intern + SWE + IBM pings you only for IBM jobs in the Intern SWE thread.\n\n"
            )
        else:
            title = f"3 · Choose companies · page {panel['key'].split('-')[1]}"
            description = (
                "React with the emoji beside each company you want to follow. "
                "Emojis apply only to this message. You can choose companies on multiple pages.\n"
                "**Company pings require selections in both sections 1 and 2.**\n\n"
            )
        lines = []
        for option in panel["options"]:
            label = discord.utils.escape_markdown(option["label"])
            if option["section"] == "track":
                channel_id = self.config.consolidated_channel_id_for_track(option["key"])
                label += f" — <#{channel_id}>" if channel_id else " — currently unavailable"
            if option["section"] == "company" and option["key"] not in COMPANY_SOURCE_REGISTRY:
                label += " — no longer directly scraped"
            lines.append(f"{option['emoji']} — {label}")
        embed = discord.Embed(title=title, description=description + "\n".join(lines), color=discord.Color.blurple())
        embed.set_footer(text=self._marker(panel["key"]))
        return embed

    @monitor_operation("notifications.synchronize")
    async def synchronize(self) -> None:
        if not self.config.discord_notification_channel_id or not self.client or not self.client.user:
            return
        async with self._sync_lock:
            # A healthy gateway keeps SQL preferences current while REST reads
            # run. Only the final snapshot swap needs the preference lock.
            generation = self._generation
            self._sync_events = []
            phase, completed, users_read = "validate JSON mappings", 0, 0
            removed_groups, removed_reactions = 0, 0
            missing_seeds = "unavailable"
            try:
                panels = load_notification_panels()
                phase = "resolve channel"
                channel_id = self.config.discord_notification_channel_id
                channel = self.client.get_channel(channel_id) or await retry_discord_read(
                    lambda: self.client.fetch_channel(channel_id))
                if not isinstance(channel, discord.TextChannel) and not hasattr(channel, "history"):
                    raise NotificationSetupError("notification destination is not a guild text channel")
                phase = "check permissions"
                permissions = channel.permissions_for(channel.guild.me)
                required = ("view_channel", "send_messages", "embed_links", "read_message_history")
                missing = [name for name in required if not getattr(permissions, name, False)]
                if missing:
                    raise NotificationSetupError("missing panel permissions: " + ", ".join(missing))
                phase = "recover bot panels"
                existing = await retry_discord_read(lambda: self._recover_panels(channel))
                if existing.keys() - {panel["key"] for panel in panels}:
                    raise NotificationSetupError("existing bot panel is missing from JSON; restore its mapping before syncing")
                # Discord requires Add Reactions only for an emoji absent from
                # the message. Preflight all panels before editing any of them.
                if not getattr(permissions, "add_reactions", False):
                    phase = "check reaction seeding permissions"
                    missing_panels = []
                    missing_seeds = 0
                    for panel in panels:
                        message = existing.get(panel["key"])
                        present = {str(reaction.emoji) for reaction in message.reactions} if message else set()
                        count = sum(option["emoji"] not in present for option in panel["options"])
                        if count:
                            missing_panels.append(panel["key"])
                            missing_seeds += count
                    if missing_seeds:
                        raise NotificationSetupError(
                            f"missing panel permission: add_reactions; {missing_seeds} absent emoji seeds "
                            f"across panels={','.join(missing_panels)}. Grant Add Reactions to the bot "
                            "in the panel channel; the next 60-second sweep retries. "
                            "No panel edits or preference snapshot committed in this attempt"
                        )
                selections, message_options = set(), {}
                for panel in panels:
                    phase = f"prepare {panel['key']}"
                    embed = self._embed(panel)
                    message = existing.get(panel["key"])
                    if message is None:
                        self._ready = False  # A lost panel invalidates its old selections.
                        message = await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                    reactions = {str(reaction.emoji): reaction for reaction in message.reactions}
                    removed = {emoji.replace("\ufe0f", "") for emoji in panel.get("removed_emojis", [])}
                    for emoji, reaction in list(reactions.items()):
                        if emoji.replace("\ufe0f", "") not in removed:
                            continue
                        self._ready = False
                        phase = f"remove retired company reaction on {panel['key']}"
                        count = reaction.normal_count + reaction.burst_count
                        removed_reactions += count
                        # Free a slot before adding the replacement to a full panel.
                        # Removing only our seed does not require Manage Messages.
                        if reaction.me and count == 1:
                            await message.remove_reaction(reaction.emoji, self.client.user)
                        else:
                            if not getattr(permissions, "manage_messages", False):
                                raise NotificationSetupError(
                                    f"retired reaction has {count} reactions; expected Manage Messages "
                                    "permission to clear user reactions, observed permission missing"
                                )
                            await message.clear_reaction(reaction.emoji)
                        del reactions[emoji]
                        removed_groups += 1
                    if message.embeds[0].to_dict() != embed.to_dict():
                        phase = f"update {panel['key']} embed"
                        await message.edit(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                    options = {option["emoji"]: option for option in panel["options"]}
                    message_options[message.id] = panel["options"]
                    for emoji, option in options.items():
                        reaction = reactions.get(emoji)
                        if reaction is None or not reaction.me:
                            phase = f"seed reactions for {panel['key']}"
                            await message.add_reaction(emoji)
                        if reaction is None:
                            continue
                        phase = f"read reactions for {panel['key']}"
                        for kind, count in ((discord.ReactionType.normal, reaction.normal_count),
                                            (discord.ReactionType.burst, reaction.burst_count)):
                            if not count:
                                continue
                            if kind == discord.ReactionType.normal and count == 1 and reaction.me:
                                continue  # Fresh history proves this is only our seed.
                            users = await collect_discord_read(lambda: reaction.users(limit=None, type=kind))
                            for user in users:
                                users_read += 1
                                if not user.bot:
                                    selections.add((user.id, option["section"], option["key"], kind.value))
                    completed += 1
                phase = "commit complete reaction snapshot"
                async with self._lock:
                    if generation == self._generation:
                        self._apply_sync_events(selections, message_options)
                        await self.database.replace_notification_preferences(channel_id, selections)
                        self._messages, self._guild_id = message_options, channel.guild.id
                        self._ready = generation == self._generation
                    self._sync_events = None
                if self._ready and self._sync_outage is not None:
                    self.logger.info("notification_sync_discord_recovered channel=%s status=%s failed_sweeps=%s",
                                     channel_id, self._sync_outage["status"], self._sync_outage["failures"])
                    self._sync_outage = None
            except Exception as error:
                self._ready = False
                event, level, metrics = self._sync_failure(error)
                self.logger.log(
                    level, event + " channel=%s phase=%s panels_completed=%s users_read=%s error_type=%s "
                    "detail=%s request_duration=unavailable sdk_retry_count=unavailable sdk_timeout=unavailable",
                    self.config.discord_notification_channel_id, phase, completed, users_read, type(error).__name__,
                    str(error) if isinstance(error, NotificationSetupError) else "unavailable; exception text withheld",
                    extra={"alert_metrics": {**metrics, "panels_completed": completed,
                                             "reaction_users_read": users_read, "retry_delay_seconds": SYNC_INTERVAL,
                                             "removed_reaction_groups": removed_groups,
                                             "removed_reactions_observed": removed_reactions,
                                             "missing_reaction_seeds": missing_seeds}},
                )
            finally:
                self._sync_events = None
        # Never drain under the synchronization lock: delivery rechecks selections.
        await self.publish_pending()

    def _apply_sync_events(self, selections: set[tuple], message_options: dict[int, list[dict]]) -> None:
        """Apply gateway changes after REST reads so a refresh cannot undo opt-outs."""
        for message_id, emoji, user_id, kind, added in self._sync_events or ():
            options = message_options.get(message_id, [])
            if emoji is not None:
                options = [option for option in options if option["emoji"] == emoji]
            for option in options:
                section, key = option["section"], option["key"]
                if added is None:
                    selections.difference_update(row for row in tuple(selections) if row[1:3] == (section, key))
                elif added:
                    selections.add((user_id, section, key, kind))
                else:
                    selections.discard((user_id, section, key, kind))

    @monitor_operation("notifications.reaction_event")
    async def reaction_event(self, payload, *, added: bool | None = None) -> None:
        if payload.channel_id != self.config.discord_notification_channel_id:
            return
        if getattr(payload, "user_id", None) == getattr(self.client.user, "id", None):
            return
        if getattr(getattr(payload, "member", None), "bot", False):
            return
        async with self._lock:
            if self._sync_events is not None:
                self._sync_events.append((payload.message_id,
                    str(payload.emoji) if hasattr(payload, "emoji") else None,
                    getattr(payload, "user_id", None), int(bool(getattr(payload, "burst", False))), added))
            if not self._ready or payload.message_id not in self._messages:
                return
            options = self._messages[payload.message_id]
            if hasattr(payload, "emoji"):
                options = [option for option in options if option["emoji"] == str(payload.emoji)]
            if not options:
                return
            try:
                if added is None:
                    await self.database.clear_notification_options(payload.channel_id, options)
                    self._wake.set()  # Restore the bot's missing seed reactions.
                else:
                    option = options[0]
                    kind = int(bool(getattr(payload, "burst", False)))
                    await self.database.update_notification_preference(
                        payload.channel_id, payload.user_id, option["section"], option["key"], kind, added=added,
                    )
            except Exception as error:
                self.invalidate()
                self.logger.error(
                    "notification_event_failed channel=%s message=%s error_type=%s "
                    "database_error_detail=unavailable query_duration=unavailable",
                    payload.channel_id, payload.message_id, type(error).__name__,
                    extra={"alert_metrics": {**_failure_metrics(error), "retry_delay_seconds": SYNC_INTERVAL}},
                )

    def deleted(self, channel_id: int, message_ids: set[int]) -> None:
        if channel_id == self.config.discord_notification_channel_id and message_ids.intersection(self._messages):
            self.invalidate()

    @staticmethod
    def _companies(job: CanonicalJob) -> list[str]:
        identity = _company_identity(job.company)
        return [key for key, source in COMPANY_SOURCE_REGISTRY.items()
                if source.source_id in job.source_names
                or identity in {_company_identity(source.company_name), _company_identity(key)}]

    async def _recipients(self, job: CanonicalJob, category: str, guild_id: int) -> set[int]:
        async with self._lock:
            if not self._ready or guild_id != self._guild_id:
                return set()
            return await self.database.notification_recipients(
                self.config.discord_notification_channel_id, job.track, category, self._companies(job),
            )

    @property
    def _queue_scope(self) -> str:
        return f"subscriber_notification:{self.config.bot_environment}:{self.config.discord_notification_channel_id}"

    @monitor_operation("notifications.card_mentions")
    async def card_mentions(self, *, job: CanonicalJob, category: str, thread,
                            content: str | None) -> tuple[str | None, discord.AllowedMentions, list[int] | None]:
        """Put the first audience batch on the card; return only unpinged recipients.

        None means no valid audience was available and recovery must choose it.
        An empty list is a valid, fully delivered (possibly empty) audience.
        Call immediately before sending the card, with no intervening awaits.
        """
        silent = (content, discord.AllowedMentions.none(), None)
        if not self.config.discord_notification_channel_id or not self._ready:
            return silent
        try:
            async with self._lock:
                generation = self._generation
                if (not self._ready or thread.guild.id != self._guild_id
                        or thread.parent_id != self.config.consolidated_channel_id_for_track(job.track)):
                    return silent
                recipients = sorted(await self.database.notification_recipients(
                    self.config.discord_notification_channel_id, job.track, category, self._companies(job)))
                if not self._ready or generation != self._generation:
                    return silent
        except Exception as error:
            self.invalidate()
            self.logger.error(
                "subscriber_card_selection_failed channel=%s thread=%s error_type=%s "
                "matched_users=unavailable request_duration=unavailable sdk_retry_count=unavailable",
                self.config.discord_notification_channel_id, thread.id, type(error).__name__,
                extra={"alert_metrics": {**_failure_metrics(error), "retry_delay_seconds": SYNC_INTERVAL}},
            )
            return silent
        batch = recipients[:MENTION_BATCH_SIZE]
        while batch:
            mentions = " ".join(f"<@{user_id}>" for user_id in batch)
            combined = mentions + (f"\n{content}" if content else "")
            if len(combined) <= 2000:
                return combined, discord.AllowedMentions(
                    everyone=False, roles=False, replied_user=False,
                    users=[discord.Object(id=user_id) for user_id in batch],
                ), recipients[len(batch):]
            batch.pop()
        return content, discord.AllowedMentions.none(), recipients

    @monitor_operation("notifications.notify")
    async def notify(self, *, job: CanonicalJob, category: str, thread, message_id: int,
                     remaining: list[int] | None = None) -> None:
        if not self.config.discord_notification_channel_id:
            return
        payload = dict(track=job.track, category=category, companies=self._companies(job),
                       guild_id=thread.guild.id, thread_id=thread.id, message_id=message_id,
                       destination_id=self.config.consolidated_channel_id_for_track(job.track), remaining=remaining)
        key = f"{self._queue_scope}:{thread.id}:{message_id}"
        try:
            await self.database.enqueue_subscriber_notification(key, payload)
        except Exception as error:
            self._queue_failure(error, "persist intent", payload)
            return
        if not self._ready:
            self.logger.info("subscriber_notification_deferred thread=%s job_message=%s reason=subscriptions_unavailable",
                             thread.id, message_id)
            self._wake.set()
        await self.publish_pending(thread=thread)

    def _queue_failure(self, error: Exception, phase: str, payload: dict) -> None:
        self.logger.error(
            "subscriber_notification_queue_failed channel=%s phase=%s thread=%s job_message=%s "
            "error_type=%s persisted_state=unavailable request_duration=unavailable sdk_retry_count=unavailable",
            self.config.discord_notification_channel_id, phase, payload.get("thread_id", "unavailable"),
            payload.get("message_id", "unavailable"), type(error).__name__,
            extra={"alert_metrics": {**_failure_metrics(error), "retry_delay_seconds": SYNC_INTERVAL}},
        )

    @monitor_operation("notifications.publish_pending")
    async def publish_pending(self, *, thread=None) -> None:
        if not self._ready:
            return
        async with self._delivery_lock:
            try:
                pending = await self.database.pending_subscriber_notifications(self._queue_scope)
            except Exception as error:
                self._queue_failure(error, "read queue", {})
                return
            for key, payload in pending:
                try:
                    await self._deliver(key, payload, thread=thread if thread and thread.id == payload["thread_id"] else None)
                except Exception as error:
                    self._queue_failure(error, "resolve destination or checkpoint batch", payload)

    async def _deliver(self, key: str, payload: dict, *, thread=None) -> None:
        if not self._ready:
            return
        if (payload["guild_id"] != self._guild_id
                or payload["destination_id"] != self.config.consolidated_channel_id_for_track(payload["track"])):
            self.logger.info("subscriber_notification_deferred thread=%s job_message=%s reason=destination_changed",
                             payload["thread_id"], payload["message_id"])
            return
        thread = thread or self.client.get_channel(payload["thread_id"]) or await self.client.fetch_channel(payload["thread_id"])
        if thread.guild.id != payload["guild_id"] or thread.parent_id != payload["destination_id"]:
            raise NotificationSetupError("queued notification destination does not match configured consolidated parent/guild")
        confirmed, attempted, recipients = 0, 0, set()
        while payload is not None:
            async with self._lock:
                generation = self._generation
                if not self._ready:
                    self.logger.info("subscriber_notification_deferred thread=%s job_message=%s reason=subscriptions_unavailable",
                                     thread.id, payload["message_id"])
                    return
                current = await self.database.notification_recipients(
                    self.config.discord_notification_channel_id, payload["track"], payload["category"],
                    [company for company in payload["companies"] if company in COMPANY_SOURCE_REGISTRY],
                )
                if not self._ready or generation != self._generation:
                    return
                recipients = current if payload["remaining"] is None else current.intersection(payload["remaining"])
                ordered = sorted(recipients)
                batch = ordered[:MENTION_BATCH_SIZE]
                remaining = {**payload, "remaining": ordered[MENTION_BATCH_SIZE:]} if len(ordered) > MENTION_BATCH_SIZE else None
                if not await self.database.advance_subscriber_notification(key, payload, remaining):
                    return
                # Invalidation may race a database await. No network send has begun,
                # so safely restore this batch for the next complete snapshot.
                if not self._ready or generation != self._generation:
                    await self.database.advance_subscriber_notification(key, remaining, payload)
                    return
            if not batch:
                return
            message_id = payload["message_id"]
            try:
                content = " ".join(f"<@{user_id}>" for user_id in batch)
                content += f"\nNew matching job: https://discord.com/channels/{thread.guild.id}/{thread.id}/{message_id}"
                attempted += 1
                await thread.send(content=content, allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, users=[discord.Object(id=user_id) for user_id in batch],
                    replied_user=False,
                ))
                confirmed += 1
            except Exception as error:
                self.logger.error(
                    "subscriber_notification_failed channel=%s thread=%s job_message=%s batches_confirmed=%s "
                    "batches_attempted=%s matched_users=%s error_type=%s request_duration=unavailable "
                    "sdk_retry_count=unavailable sdk_timeout=unavailable",
                    self.config.discord_notification_channel_id, thread.id, message_id,
                    confirmed, attempted, len(recipients), type(error).__name__,
                    extra={"alert_metrics": {**_failure_metrics(error), "batches_confirmed": confirmed,
                                             "batches_attempted": attempted, "matched_users": len(recipients),
                                             "mention_batch_limit": MENTION_BATCH_SIZE}},
                )
                return
            self.logger.info("subscriber_notification_sent thread=%s job_message=%s batch_users=%s",
                             thread.id, message_id, len(batch))
            payload = remaining
