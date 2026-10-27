"""Explain posting similarities and keep copied warning links in their destination."""

from __future__ import annotations

import asyncio
import logging
import re
from copy import deepcopy

import discord

from job_bot.utils.posting_identity import PostingEvidence, compare_postings, locations_agree, same_posting_url


WARNING_FIELD = "⚠️ Similar posting"


def warning_reason(left: PostingEvidence, right: PostingEvidence) -> str | None:
    match = compare_postings(left, right)
    if match == "duplicate":
        return ("Same application link; matching job details." if left.url.lower() == right.url.lower()
                else "Same requisition; different application links.")
    if match == "similar":
        shared = [label for label, agrees in (
            ("company", left.company and left.company == right.company),
            ("title", left.title and left.title == right.title),
            ("location", left.locations and right.locations and locations_agree(left.locations, right.locations)),
        ) if agrees]
        details = ", ".join(shared[:-1]) + " and " + shared[-1] if len(shared) > 1 else shared[0]
        links = 'different' if len(shared) == 3 else 'similar'
        return f"Same {details}; {links} application links."
    if same_posting_url(left.url, right.url):
        conflicts = [label for label, differs in (
            ("company names", left.company and right.company and left.company != right.company),
            ("titles", left.title and right.title and left.title != right.title),
            ("locations", not locations_agree(left.locations, right.locations)),
        ) if differs]
        details = ", ".join(conflicts[:-1]) + " and " + conflicts[-1] if len(conflicts) > 1 else conflicts[0]
        identity = 'application link' if left.url.lower() == right.url.lower() else 'requisition'
        return f"Same {identity}; {details} differ."
    return None


def embed_evidence(embed: discord.Embed) -> PostingEvidence:
    fields = {field.name: field.value for field in embed.fields}
    return PostingEvidence.build(fields.get("Company", ""), embed.title or "",
                                 fields.get("Location", "").split("|"), embed.url or "")


def job_marker(embed: discord.Embed) -> str | None:
    match = re.search(r"\bjobbot:[a-f0-9]{20}\b", embed.footer.text or "")
    return match[0] if match else None


class LocalPostingWarnings:
    def __init__(self) -> None:
        self._posts: dict[int, dict[int, tuple[str, PostingEvidence]]] = {}
        self._loaded: set[int] = set()

    def remember(self, channel_id: int, message_id: int, embed: discord.Embed) -> None:
        if marker := job_marker(embed):
            self._posts.setdefault(channel_id, {})[message_id] = (marker, embed_evidence(embed))

    async def localize(self, embed: discord.Embed, channel, bot_id: int, *, generate=False) -> discord.Embed:
        copied = discord.Embed.from_dict(deepcopy(embed.to_dict()))
        index = next((i for i, field in enumerate(copied.fields) if field.name == WARNING_FIELD), None)
        if index is None:
            if not generate:
                return copied
            index = len(copied.fields)
            copied.add_field(name=WARNING_FIELD, value="Matching job details.", inline=False)
        # Strip the primary-channel URL even if history is unavailable.
        reason = copied.fields[index].value.split("[View previous posting]")[0].strip().rstrip(".") + "."
        link = None
        try:
            if channel.id not in self._loaded:
                async for message in channel.history(limit=None, oldest_first=True):
                    if message.author.id == bot_id:
                        for previous in message.embeds:
                            if generate and set(re.findall(r"\b(?:DS|DSJ|GH|JB)-\d+\b", previous.footer.text or "")) != {"DS-1"}:
                                continue
                            self.remember(channel.id, int(message.id), previous)
                self._loaded.add(channel.id)
            evidence = embed_evidence(copied)
            marker = job_marker(copied)
            for message_id, (previous_marker, previous) in sorted(self._posts.get(channel.id, {}).items()):
                if previous_marker == marker:
                    continue
                explanation = warning_reason(evidence, previous)
                if explanation:
                    try:
                        await channel.fetch_message(message_id)
                    except discord.NotFound:
                        self._posts[channel.id].pop(message_id, None)
                        continue
                    reason = explanation
                    link = f"https://discord.com/channels/{channel.guild.id}/{channel.id}/{message_id}"
                    break
        except (discord.HTTPException, asyncio.TimeoutError, RuntimeError):
            self._loaded.discard(channel.id)
            logging.getLogger(__name__).warning("similarity_history_unavailable channel=%s", channel.id)
        if generate and link is None:
            copied.remove_field(index)
            return copied
        value = reason + (f" [View previous posting]({link})." if link else
                          " Earlier listing unavailable in this channel/thread.")
        copied.set_field_at(index, name=WARNING_FIELD, value=value, inline=False)
        return copied
