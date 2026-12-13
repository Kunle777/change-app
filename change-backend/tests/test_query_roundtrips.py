"""Phase 4 round-trip regression tests: no redundant database refreshes.

Update paths re-read their own just-written rows unless the refresh is
removed. These tests pin the removal: every response field is either
loaded by the initial SELECT or assigned in Python, and no trigger
rewrites tasks/users rows on UPDATE, so refresh() must never run here.
Brain Dump conversion refreshes N created rows with one batched SELECT.
"""
import os
import unittest
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://127.0.0.1:5432/change_app_test",
)

from app.braindump.service import convert_to_task  # noqa: E402
from app.tasks.models import PriorityEnum, StatusEnum  # noqa: E402
from app.tasks.schemas import SeriesEditRequest, TaskUpdate  # noqa: E402
from app.tasks.service import (  # noqa: E402
    cancel_task,
    edit_task_series,
    reschedule_task,
    snooze_task,
    update_task,
)
from app.users.service import (  # noqa: E402
    set_country_code,
    update_fcm_token,
)


class RoundTripSession:
    """Fake session: canned SELECT results, records refresh/execute calls."""

    def __init__(self, *, task=None, series=None, user=None, ent=None, dump=None):
        self.task = task
        self.series = series
        self.user = user
        self.ent = ent
        self.dump = dump
        self.added = []
        self.statements = []
        self.flush = AsyncMock()
        self.refresh = AsyncMock()
        self.commit = AsyncMock()
        self.rollback = AsyncMock()

    async def execute(self, statement, *args, **kwargs):
        sql = str(statement)
        self.statements.append(sql)
        if "FROM task_series" in sql:
            hit = self.series
        elif "FROM tasks" in sql:
            hit = self.task
        elif "FROM users" in sql:
            hit = self.user
        elif "FROM feature_entitlements" in sql:
            hit = self.ent
        elif "FROM brain_dumps" in sql:
            hit = self.dump
        else:
            hit = None
        rows = [] if hit is None else [hit]
        return SimpleNamespace(
            scalar_one_or_none=lambda: hit,
            scalar_one=lambda: hit,
            scalars=lambda: SimpleNamespace(all=lambda: list(rows)),
        )

    def add(self, value):
        self.added.append(value)

    def begin_nested(self):
        @asynccontextmanager
        async def nested():
            yield self

        return nested()


def make_task(**overrides):
    values = {
        "id": uuid.uuid4(),
        "user_id": uuid.uuid4(),
        "title": "original",
        "description": None,
        "priority": PriorityEnum.medium,
        "status": StatusEnum.pending,
        "due_date": None,
        "due_date_is_all_day": None,
        "reminder_time": None,
        "completed_at": None,
        "series_id": None,
        "is_deleted": False,
        "deleted_at": None,
        "is_reminder_sent": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class NoRedundantRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_update_task_returns_without_refresh(self):
        task = make_task()
        db = RoundTripSession(task=task)

        result = await update_task(db, task.id, TaskUpdate(title="renamed"), task.user_id)

        self.assertIs(result, task)
        self.assertEqual(task.title, "renamed")
        db.refresh.assert_not_awaited()
        db.commit.assert_awaited_once()

    async def test_reschedule_task_returns_without_refresh(self):
        task = make_task()
        db = RoundTripSession(task=task)
        new_due = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)

        result = await reschedule_task(db, task.id, task.user_id, new_due, None)

        self.assertIs(result, task)
        self.assertEqual(task.due_date, new_due)
        db.refresh.assert_not_awaited()
        db.commit.assert_awaited_once()

    async def test_cancel_task_returns_without_refresh(self):
        task = make_task()
        db = RoundTripSession(task=task)

        result = await cancel_task(db, task.id, task.user_id)

        self.assertIs(result, task)
        self.assertTrue(task.is_deleted)
        db.refresh.assert_not_awaited()
        db.commit.assert_awaited_once()

    async def test_snooze_task_returns_without_refresh(self):
        task = make_task()
        db = RoundTripSession(task=task)

        result = await snooze_task(db, task.id, task.user_id, None, "Africa/Lagos")

        self.assertIs(result, task)
        self.assertIsNotNone(task.reminder_time)
        self.assertFalse(task.is_reminder_sent)
        db.refresh.assert_not_awaited()
        db.commit.assert_awaited_once()

    async def test_edit_task_series_occurrence_returns_without_refresh(self):
        series_id = uuid.uuid4()
        task = make_task(series_id=series_id)
        series = SimpleNamespace(id=series_id)
        db = RoundTripSession(task=task, series=series)
        edit = SeriesEditRequest(
            scope="occurrence",
            title="edited",
            description="desc",
            priority=PriorityEnum.high,
        )

        result = await edit_task_series(db, task.id, task.user_id, edit)

        self.assertIs(result, task)
        self.assertEqual(task.title, "edited")
        db.refresh.assert_not_awaited()
        db.commit.assert_awaited_once()

    async def test_update_fcm_token_returns_without_refresh(self):
        user = SimpleNamespace(id=uuid.uuid4(), fcm_token=None)
        db = RoundTripSession()

        result = await update_fcm_token(db, user, "token-123")

        self.assertIs(result, user)
        self.assertEqual(user.fcm_token, "token-123")
        db.refresh.assert_not_awaited()
        db.commit.assert_awaited_once()

    async def test_set_country_code_returns_without_refresh(self):
        user = SimpleNamespace(id=uuid.uuid4(), country_code=None)
        ent = SimpleNamespace(user_id=user.id)
        db = RoundTripSession(user=user, ent=ent)

        result = await set_country_code(db, user.id, "ng")

        self.assertIs(result, ent)
        self.assertEqual(user.country_code, "NG")
        db.refresh.assert_not_awaited()

    async def test_convert_refreshes_created_tasks_with_one_batched_select(self):
        user_id = uuid.uuid4()
        dump = SimpleNamespace(
            id=uuid.uuid4(), user_id=user_id, is_converted=False,
            created_task_id=None,
        )
        db = RoundTripSession(dump=dump)
        suggestions = [
            {"title": "first", "priority": "high"},
            {"title": "second", "priority": "low"},
            {"title": "third", "priority": "medium"},
        ]

        with patch("app.braindump.service.log_task_event", new_callable=AsyncMock):
            tasks = await convert_to_task(db, dump.id, user_id, suggestions)

        self.assertEqual(len(tasks), 3)
        self.assertTrue(dump.is_converted)
        db.refresh.assert_not_awaited()
        # Dump lock-select + one batched re-select, regardless of N.
        self.assertEqual(len(db.statements), 2)
        self.assertIn("FROM brain_dumps", db.statements[0])
        self.assertIn("FROM tasks", db.statements[1])
        self.assertIn("IN", db.statements[1])

    async def test_convert_with_no_suggestions_skips_batch_select(self):
        user_id = uuid.uuid4()
        dump = SimpleNamespace(
            id=uuid.uuid4(), user_id=user_id, is_converted=False,
            created_task_id=None,
        )
        db = RoundTripSession(dump=dump)

        with patch("app.braindump.service.log_task_event", new_callable=AsyncMock):
            tasks = await convert_to_task(db, dump.id, user_id, [])

        self.assertEqual(tasks, [])
        self.assertEqual(len(db.statements), 1)
        db.refresh.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
