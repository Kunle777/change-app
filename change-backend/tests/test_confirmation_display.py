import os
import unittest
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from app.ai import tool_executor  # noqa: E402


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


class FormatUserDatetimeTests(unittest.TestCase):
    def test_timed_lagos_evening(self):
        rendered = tool_executor._format_user_datetime(
            datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc), _user()
        )
        self.assertEqual(rendered, "Sun 13 Dec, 4:00 PM WAT")

    def test_date_only_renders_day_without_time(self):
        rendered = tool_executor._format_user_datetime(
            datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc),
            _user(),
            date_only=True,
        )
        self.assertEqual(rendered, "Sun 13 Dec")

    def test_other_timezone_uses_local_day_and_abbrev(self):
        rendered = tool_executor._format_user_datetime(
            datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc),
            _user("America/New_York"),
        )
        self.assertEqual(rendered, "Sun 13 Dec, 10:00 AM EST")

    def test_midnight_boundary_renders_lagos_day(self):
        # 00:30 WAT on the 14th is 23:30 UTC on the 13th.
        rendered = tool_executor._format_user_datetime(
            datetime(2026, 12, 13, 23, 30, tzinfo=timezone.utc), _user()
        )
        self.assertEqual(rendered, "Mon 14 Dec, 12:30 AM WAT")

    def test_missing_timezone_falls_back_without_failing(self):
        user = SimpleNamespace(id=uuid.uuid4())
        rendered = tool_executor._format_user_datetime(
            datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc), user
        )
        self.assertEqual(rendered, "Sun 13 Dec, 4:00 PM WAT")

    def test_invalid_timezone_falls_back_without_failing(self):
        rendered = tool_executor._format_user_datetime(
            datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc),
            _user("Mars/Olympus"),
        )
        self.assertEqual(rendered, "Sun 13 Dec, 4:00 PM WAT")

    def test_none_and_naive_inputs(self):
        self.assertEqual(tool_executor._format_user_datetime(None, _user()), "")
        rendered = tool_executor._format_user_datetime(
            datetime(2026, 12, 13, 15, 0), _user()
        )
        self.assertEqual(rendered, "Sun 13 Dec, 4:00 PM WAT")


class ConfirmationSummaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_summary_readable_with_structured_iso_kept(self):
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {
                "title": "read on C Sharp",
                "due_date": "2026-12-13T16:00:00",
                "reminder_time": "2026-12-13T15:30:00",
            },
            request_message="Add a task to read on C Sharp for December 13, 2026 at 4 PM",
        )
        self.assertEqual(normalized["due_date"], "2026-12-13T15:00:00+00:00")
        self.assertEqual(normalized["reminder_time"], "2026-12-13T14:30:00+00:00")
        self.assertIn("due Sun 13 Dec, 4:00 PM WAT", summary)
        self.assertIn("reminder at Sun 13 Dec, 3:30 PM WAT", summary)
        self.assertNotIn("2026-12-13T", summary)
        self.assertNotIn("+00:00", summary)

    async def test_date_only_summary_has_no_time(self):
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {"title": "read on C Sharp", "due_date": "2026-12-13"},
            request_message="Add a task to read on C Sharp for December 13, 2026",
        )
        self.assertTrue(normalized["due_date_is_all_day"])
        self.assertIn("due Sun 13 Dec?", summary)
        self.assertNotIn("2026-12-13", summary)
        self.assertNotIn("AM", summary)
        self.assertNotIn("PM", summary)


if __name__ == "__main__":
    unittest.main()
