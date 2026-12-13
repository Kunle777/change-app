import os
import unittest
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from app.ai import tool_executor  # noqa: E402
from app.tasks.models import PriorityEnum, StatusEnum  # noqa: E402


class FakeResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value

    def scalars(self):
        return self

    def all(self):
        return self.value


class FakeSession:
    def __init__(self, result=None):
        self.execute = AsyncMock(return_value=FakeResult(result))
        self.add = Mock()
        self.flush = AsyncMock()
        self.refresh = AsyncMock()
        self.commit = AsyncMock()
        self.rollback = AsyncMock()


def _user(tz="Africa/Lagos"):
    user = SimpleNamespace(id=uuid.uuid4())
    user.last_active_timezone = tz
    return user


def _task(**overrides):
    values = {
        "id": uuid.uuid4(),
        "title": "read on C Sharp",
        "status": StatusEnum.pending,
        "priority": PriorityEnum.medium,
        "is_deleted": False,
        "due_date": datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc),
        "due_date_is_all_day": False,
        "reminder_time": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _task_service_with(task):
    service = SimpleNamespace(
        get_task_by_id=AsyncMock(return_value=task),
    )
    return patch.object(tool_executor, "task_service", service)


NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
MESSAGE = "Add a task to read on C Sharp for December 13, 2026 at 4 PM"


class ReminderDefaultCreateTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_reminder_gets_thirty_minute_default(self):
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {"title": "read on C Sharp", "due_date": "2026-12-13T16:00:00"},
            request_message=MESSAGE,
            now=NOW,
        )
        self.assertEqual(normalized["reminder_time"], "2026-12-13T14:30:00+00:00")
        self.assertIn("3:30 PM WAT", summary)
        self.assertIn("30 minutes before the deadline", summary)

    async def test_explicit_reminder_honored_exactly(self):
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {
                "title": "read on C Sharp",
                "due_date": "2026-12-13T16:00:00",
                "reminder_time": "2026-12-13T12:00:00",
            },
            request_message=MESSAGE,
            now=NOW,
        )
        self.assertEqual(normalized["reminder_time"], "2026-12-13T11:00:00+00:00")
        self.assertNotIn("30 minutes before the deadline", summary)

    async def test_explicit_decline_leaves_no_reminder(self):
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {"title": "read on C Sharp", "due_date": "2026-12-13T16:00:00"},
            request_message="Add a task to read on C Sharp for December 13, 2026 at 4 PM, no reminder please",
            now=NOW,
        )
        self.assertNotIn("reminder_time", normalized)
        self.assertIn("no reminder, as requested", summary)

    async def test_model_echo_at_deadline_gets_default(self):
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {
                "title": "read on C Sharp",
                "due_date": "2026-12-13T16:00:00",
                "reminder_time": "2026-12-13T16:00:00",
            },
            request_message=MESSAGE,
            now=NOW,
        )
        self.assertEqual(normalized["reminder_time"], "2026-12-13T14:30:00+00:00")
        self.assertIn("30 minutes before the deadline", summary)

    async def test_explicit_request_at_deadline_is_honored(self):
        normalized, _ = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {
                "title": "read on C Sharp",
                "due_date": "2026-12-13T16:00:00",
                "reminder_time": "2026-12-13T16:00:00",
            },
            request_message="Add a task to read on C Sharp for December 13, 2026 at 4 PM and remind me at 4 PM",
            now=NOW,
        )
        self.assertEqual(normalized["reminder_time"], "2026-12-13T15:00:00+00:00")

    async def test_date_only_gets_no_reminder(self):
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {"title": "read on C Sharp", "due_date": "2026-12-13"},
            request_message="Add a task to read on C Sharp for December 13, 2026",
            now=NOW,
        )
        self.assertNotIn("reminder_time", normalized)
        self.assertNotIn("reminder", summary.lower().replace("read on", ""))

    async def test_deadline_within_thirty_minutes_reports_honestly(self):
        soon = datetime(2026, 12, 1, 13, 10, tzinfo=timezone.utc)
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {"title": "quick call", "due_date": soon.isoformat()},
            request_message="Remind me to make a quick call on 2026-12-01 at 2:10 PM",
            now=datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc),
        )
        self.assertNotIn("reminder_time", normalized)
        self.assertIn("too close for a 30-minute heads-up", summary)

    async def test_lagos_day_boundary(self):
        # 00:15 WAT due -> 23:45 prior day (UTC 22:45 prior day).
        normalized, _ = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {"title": "midnight oil", "due_date": "2026-12-14T00:15:00"},
            request_message="Add midnight oil for December 14, 2026 at 12:15 AM",
            now=NOW,
        )
        self.assertEqual(normalized["reminder_time"], "2026-12-13T22:45:00+00:00")

    async def test_execute_create_applies_default(self):
        created = _task(reminder_time=datetime(2026, 12, 13, 14, 30, tzinfo=timezone.utc))
        service = SimpleNamespace(
            get_task_by_id=AsyncMock(return_value=created),
            create_task=AsyncMock(return_value=created),
        )
        with patch.object(tool_executor, "task_service", service):
            outcome = await tool_executor.execute_tool(
                FakeSession(),
                _user(),
                "create_task",
                {"title": "read on C Sharp", "due_date": "2026-12-13T16:00:00"},
                request_message=MESSAGE,
                now=NOW,
            )
        self.assertEqual(outcome["status"], "created")
        self.assertEqual(outcome["reminder_note"], "default")
        stored = service.create_task.await_args.args[1]
        self.assertEqual(
            stored.reminder_time, datetime(2026, 12, 13, 14, 30, tzinfo=timezone.utc)
        )

    async def test_execute_from_pending_honors_staged_contract(self):
        created = _task(reminder_time=None)
        service = SimpleNamespace(
            get_task_by_id=AsyncMock(return_value=created),
            create_task=AsyncMock(return_value=created),
        )
        with patch.object(tool_executor, "task_service", service):
            outcome = await tool_executor.execute_tool(
                FakeSession(),
                _user(),
                "create_task",
                {"title": "read on C Sharp", "due_date": "2026-12-13T16:00:00"},
                from_pending=True,
                now=NOW,
            )
        self.assertEqual(outcome["status"], "created")
        self.assertNotIn("reminder_note", outcome)
        stored = service.create_task.await_args.args[1]
        self.assertIsNone(stored.reminder_time)


class ReminderDefaultUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_due_change_on_reminderless_task_gets_default(self):
        task = _task(reminder_time=None)
        with _task_service_with(task):
            normalized, summary = await tool_executor.validate_confirmation_tool(
                FakeSession(),
                _user(),
                "update_task",
                {"task_id": str(task.id), "due_date": "2026-12-14T16:00:00"},
                request_message="Move it to December 14, 2026 at 4 PM",
                now=NOW,
            )
        self.assertEqual(normalized["reminder_time"], "2026-12-14T14:30:00+00:00")
        self.assertIn("30 minutes before the deadline", summary)

    async def test_priority_only_update_invents_nothing(self):
        task = _task(reminder_time=None)
        with _task_service_with(task):
            normalized, summary = await tool_executor.validate_confirmation_tool(
                FakeSession(),
                _user(),
                "update_task",
                {"task_id": str(task.id), "priority": "high"},
                request_message="Make it high priority",
                now=NOW,
            )
        self.assertNotIn("reminder_time", normalized)
        self.assertNotIn("reminder", summary)

    async def test_existing_reminder_is_left_alone(self):
        task = _task(
            reminder_time=datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
        )
        with _task_service_with(task):
            normalized, _ = await tool_executor.validate_confirmation_tool(
                FakeSession(),
                _user(),
                "update_task",
                {"task_id": str(task.id), "due_date": "2026-12-14T16:00:00"},
                request_message="Move it to December 14, 2026 at 4 PM",
                now=NOW,
            )
        self.assertNotIn("reminder_time", normalized)

    async def test_single_reminder_field_never_duplicates(self):
        # The default writes one reminder_time value; the task model holds one.
        task = _task(reminder_time=None)
        with _task_service_with(task):
            normalized, _ = await tool_executor.validate_confirmation_tool(
                FakeSession(),
                _user(),
                "update_task",
                {
                    "task_id": str(task.id),
                    "due_date": "2026-12-14T16:00:00",
                    "reminder_time": "2026-12-14T10:00:00",
                },
                request_message="Move it to December 14, 2026 at 4 PM, remind me at 10 AM",
                now=NOW,
            )
        self.assertEqual(
            list(normalized).count("reminder_time"), 1
        )
        self.assertEqual(normalized["reminder_time"], "2026-12-14T09:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
