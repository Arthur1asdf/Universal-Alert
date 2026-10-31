"""Durable message snapshots on SQLite and disposable PostgreSQL."""
import pytest

from job_bot.database import Database
from test_schema_cleanup import cleanup_postgres_url  # noqa: F401


@pytest.fixture(params=["sqlite", "postgres"])
def activity_dsn(request, tmp_path):
    if request.param == "postgres":
        return request.getfixturevalue("cleanup_postgres_url")
    return str(tmp_path / "activity.db")


@pytest.mark.asyncio
async def test_content_survives_restart_and_consumption_prevents_resurrection(activity_dsn):
    key = "server_activity:prod:555:123:222:777"
    original = {"author": "alice", "content": "original", "attachments": [{"filename": "a.txt"}]}
    db = Database(activity_dsn)
    try:
        await db.initialize()
        assert await db.activity_state(key) is None
        await db.activity_state(key, original)
        await db.activity_state(key, {"content": "edited"})
        await db.activity_state(key, {"content": "stale", "stickers": []}, historical=True)
    finally:
        await db.close()
    db = Database(activity_dsn)
    try:
        await db.initialize()
        expected = {**original, "content": "edited", "stickers": []}
        assert await db.activity_state(key) == expected
        await db.activity_state(key, {"content": "newer history", "revision": 2}, historical=True)
        expected.update(content="newer history", revision=2)
        await db.activity_state(key, {"content": "older history", "revision": 1}, historical=True)
        assert await db.activity_state(key) == expected
        assert await db.activity_state(key, consume=True) == expected
        await db.activity_state(key, original, historical=True)
        await db.activity_state(key, {"content": "late edit"})
        assert await db.activity_state(key) == {"deleted": True}
        assert await db.activity_state(key, consume=True) == {"deleted": True}
        # Tombstone also protects messages deleted before their first observation.
        assert await db.activity_state(key + "1", consume=True) is None
        await db.activity_state(key + "1", original)
        assert await db.activity_state(key + "1") == {"deleted": True}
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_scope_is_literal_and_cursors_survive_startup(activity_dsn):
    keys = [f"server_activity:{scope}:123:222:cursor" for scope in
            ("dev_test:555", "devXtest:555", "prod:555", "dev_test:556")]
    db = Database(activity_dsn)
    try:
        await db.initialize()
        for index, key in enumerate(keys):
            await db.activity_state(key, {"newest": index, "oldest": index})
        await db.activity_state(keys[0], {"complete": True})
        for index, key in enumerate(keys):
            assert (await db.activity_state(key))["newest"] == index
        with pytest.raises(ValueError):
            await db.activity_state("feed_state", {"content": "bad namespace"})
        with pytest.raises(TypeError):
            await db.activity_state(keys[0], {"invalid": object()})
        assert (await db.activity_state(keys[0])) == {"newest": 0, "oldest": 0, "complete": True}
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_history_page_atomicity_scope_edits_and_tombstones(activity_dsn):
    db = Database(activity_dsn)
    prefix = "server_activity:prod:555:123:222:"
    try:
        await db.initialize()
        await db.activity_state(prefix + "1", {"content": "live edit", "revision": 2})
        await db.activity_state(prefix + "2", consume=True)
        await db.save_activity_history_page(prefix + "history", {"oldest": 1}, [
            (prefix + "1", {"content": "old", "revision": 0}),
            (prefix + "2", {"content": "deleted"}),
            (prefix + "3", {"content": "captured"}),
        ])
        assert (await db.activity_state(prefix + "1"))["content"] == "live edit"
        assert await db.activity_state(prefix + "2") == {"deleted": True}
        assert (await db.activity_state(prefix + "3"))["content"] == "captured"
        assert await db.activity_state(prefix + "history") == {"oldest": 1}
        with pytest.raises(TypeError):
            await db.save_activity_history_page(prefix + "history", {"oldest": 0}, [
                (prefix + "4", {"content": "must roll back"}), (prefix + "5", {"invalid": object()}),
            ])
        assert await db.activity_state(prefix + "4") is None
        assert await db.activity_state(prefix + "history") == {"oldest": 1}
        for rows in ([(prefix.replace(":222:", ":999:") + "9", {})],
                     [(prefix + str(n), {}) for n in range(101)], [(prefix + "1", {}), (prefix + "1", {})]):
            with pytest.raises(ValueError):
                await db.save_activity_history_page(prefix + "history", {}, rows)
    finally:
        await db.close()
