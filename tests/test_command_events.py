from __future__ import annotations

from types import SimpleNamespace

from job_bot.bot import build_command_event_payload, build_runtime_instance_id


def test_build_runtime_instance_id_uses_hostname_and_pid() -> None:
    assert build_runtime_instance_id(hostname="vps-f77add1e", pid=1234) == "vps-f77add1e:1234"


def test_build_command_event_payload_extracts_command_metadata() -> None:
    ctx = SimpleNamespace(
        message=SimpleNamespace(id=123),
        command=SimpleNamespace(qualified_name="help"),
        author=SimpleNamespace(id=456),
        channel=SimpleNamespace(id=789),
        guild=SimpleNamespace(id=321),
    )

    assert build_command_event_payload(ctx) == {
        "message_id": "123",
        "command_name": "help",
        "author_user_id": "456",
        "channel_id": "789",
        "guild_id": "321",
    }


def test_build_command_event_payload_returns_none_without_command() -> None:
    ctx = SimpleNamespace(
        message=SimpleNamespace(id=123),
        command=None,
        author=SimpleNamespace(id=456),
        channel=SimpleNamespace(id=789),
        guild=None,
    )

    assert build_command_event_payload(ctx) is None
