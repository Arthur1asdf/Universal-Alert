"""Safe snapshots and deletion-log presentation; never execute saved content."""
from __future__ import annotations

import io
import json
from datetime import datetime

import discord


CONTENT_FIELDS = ("content", "attachments", "embeds", "sticker_items", "poll")


def user_label(user) -> str:
    name = discord.utils.escape_mentions(discord.utils.escape_markdown(str(user)[:80]))
    return f"{name} (ID `{user.id}`)"


def content_patch(data: dict) -> dict:
    patch = {key: data[key] for key in CONTENT_FIELDS if key in data}
    if data.get("edited_timestamp"):
        patch["revision"] = datetime.fromisoformat(data["edited_timestamp"].replace("Z", "+00:00")).timestamp()
    if "attachments" in patch:
        patch["attachments"] = [
            {key: item[key] for key in ("filename", "url", "size", "content_type", "description") if key in item}
            for item in patch["attachments"]
        ]
    return patch


def message_snapshot(message) -> dict:
    snapshot = {"author": user_label(message.author), "bot": message.author.bot,
                "revision": message.edited_at.timestamp() if message.edited_at else 0}
    if message.author.bot:
        return snapshot
    return {**snapshot, **content_patch({
        "content": message.content,
        "attachments": [item.to_dict() for item in message.attachments],
        "embeds": [item.to_dict() for item in message.embeds],
        "sticker_items": [{"name": item.name, "id": str(item.id)} for item in message.stickers],
        "poll": message.poll._to_dict() if message.poll is not None else None,
    })}


def deletion_body(channel_id: int, message_id: int, snapshot: dict | None) -> tuple[str, discord.File | None]:
    snapshot = snapshot or {}
    header = (f"**Message deleted**\nChannel: <#{channel_id}>\n"
              f"Author: {snapshot.get('author', 'Unavailable (message not captured)')}\n"
              f"Message ID: `{message_id}`\n")
    if "content" not in snapshot:
        body = "Content unavailable: this message was deleted before its content was saved."
        file = None
    else:
        content = snapshot["content"] or "(No text)"
        escaped = discord.utils.escape_mentions(discord.utils.escape_markdown(content))
        quoted = "\n".join("> " + line for line in escaped.splitlines())
        preview = quoted[:900]
        body = f"**Deleted content**\n{preview}"
        extras = {key: snapshot[key] for key in CONTENT_FIELDS if key != "content" and snapshot.get(key)}
        if snapshot.get("attachments"):
            names = ", ".join(item.get("filename", "unnamed") for item in snapshot["attachments"])
            body += "\nAttachments: " + discord.utils.escape_mentions(discord.utils.escape_markdown(names))[:220]
        file = None
        if len(quoted) > 900 or extras:
            full = f"Message ID: {message_id}\nChannel ID: {channel_id}\nAuthor: {snapshot.get('author', 'Unavailable')}\n\n{content}"
            if extras:
                full += "\n\nSaved attachments/embeds/stickers/poll:\n" + json.dumps(extras, ensure_ascii=False, indent=2)
            if snapshot.get("attachments"):
                full += "\n\nAttachment files are not archived; Discord URLs may expire or stop working after deletion."
            file = discord.File(io.BytesIO(full.encode()), filename=f"deleted-message-{message_id}.txt")
            body += "\nFull saved text and available details are attached."
    return header + body + "\nDeleted by: unavailable (the deletion event does not identify the actor).", file
