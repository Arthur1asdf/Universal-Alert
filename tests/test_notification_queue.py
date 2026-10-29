"""Subscriber intent persistence and batch claims on both supported databases."""
import pytest

from job_bot.database import Database
from test_schema_cleanup import cleanup_postgres_url  # noqa: F401


@pytest.fixture(params=["sqlite", "postgres"])
def notification_dsn(request, tmp_path):
    if request.param == "postgres":
        return request.getfixturevalue("cleanup_postgres_url")
    return str(tmp_path / "notifications.db")


@pytest.mark.asyncio
async def test_pending_and_completed_notifications_survive_database_startup(notification_dsn):
    scope = "subscriber_notification:dev:555"
    key = f"{scope}:888:987"
    original = {"thread_id": 888, "message_id": 987, "remaining": None}
    remaining = {**original, "remaining": [101, 102]}
    database = Database(notification_dsn)
    try:
        await database.initialize()
        await database.enqueue_subscriber_notification(key, original)
        await database.enqueue_subscriber_notification(key, {**original, "thread_id": 999})
        assert await database.pending_subscriber_notifications(scope) == [(key, original)]
        assert await database.advance_subscriber_notification(key, original, remaining)
        assert not await database.advance_subscriber_notification(key, original, None)
    finally:
        await database.close()

    database = Database(notification_dsn)
    try:
        await database.initialize()
        assert await database.pending_subscriber_notifications(scope) == [(key, remaining)]
        assert await database.advance_subscriber_notification(key, remaining, None)
    finally:
        await database.close()

    database = Database(notification_dsn)
    try:
        await database.initialize()
        await database.enqueue_subscriber_notification(key, original)
        assert await database.pending_subscriber_notifications(scope) == []
        assert not await database.advance_subscriber_notification(key, remaining, None)
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_queue_scope_treats_environment_and_panel_as_literal_values(notification_dsn):
    database = Database(notification_dsn)
    scopes = ["subscriber_notification:dev_test:555", "subscriber_notification:devXtest:555",
              "subscriber_notification:prod:555", "subscriber_notification:dev_test:777"]
    try:
        await database.initialize()
        for index, scope in enumerate(scopes):
            await database.enqueue_subscriber_notification(f"{scope}:888:987", {"index": index})
        for index, scope in enumerate(scopes):
            assert await database.pending_subscriber_notifications(scope) == [(f"{scope}:888:987", {"index": index})]
    finally:
        await database.close()
