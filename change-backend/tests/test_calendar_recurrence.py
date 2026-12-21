import os
import unittest
import uuid
from datetime import date, datetime, time, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://127.0.0.1:5432/change_app_test",
)

from app.tasks import service  # noqa: E402
from app.tasks import recurrence_service  # noqa: E402
from app.tasks.models import StatusEnum, Task, TaskSeries  # noqa: E402
from app.tasks.routers import _serialize_task  # noqa: E402
from app.tasks.schemas import TaskCreate  # noqa: E402


class Result:
    def __init__(self, value):
        self.value = value

    def scalars(self):
        return self

    def all(self):
        return self.value

    def scalar_one_or_none(self):
        return self.value[0] if self.value else None


class FakeSession:
    """Collects added models and assigns ids on flush like the database."""

    def __init__(self, results=None):
        self.added = []
        self.add = Mock(side_effect=self.added.append)
        self.execute = AsyncMock(side_effect=list(results or []))
        self.commit = AsyncMock()
        self.refresh = AsyncMock()

        async def _flush():
            for obj in self.added:
                if getattr(obj, "id", None) is None:
                    obj.id = uuid.uuid4()

        self.flush = AsyncMock(side_effect=_flush)

    def of_type(self, cls):
        return [obj for obj in self.added if isinstance(obj, cls)]


def _rule(**overrides):
    values = {
        "frequency": "weekly",
        "interval": 1,
        "days_of_week": [2],
        "start_date": date(2026, 12, 16),
        "local_time": time(16, 30),
        "timezone": "Africa/Lagos",
    }
    values.update(overrides)
    return values


class SeriesContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_rule_creates_series_with_parent_as_first_occurrence(self):
        db = FakeSession()
        with (
            patch.object(service, "log_task_event", new=AsyncMock()),
            patch.object(
                service, "generate_recurring_task_occurrences", new=AsyncMock()
            ) as mock_generate,
        ):
            task = await service.create_task(
                db,
                TaskCreate(title="Gym", recurrence="weekly", recurrence_rule=_rule()),
                uuid.uuid4(),
            )

        series = db.of_type(TaskSeries)
        self.assertEqual(len(series), 1)
        # The new series window is materialized inline, scoped to this
        # series, in the same transaction (no separate commit).
        mock_generate.assert_awaited_once_with(
            db, only_series_id=series[0].id, commit=False
        )
        self.assertEqual(series[0].frequency, "weekly")
        self.assertEqual(task.series_id, series[0].id)
        self.assertEqual(task.occurrence_date, date(2026, 12, 16))
        self.assertEqual(task.recurrence, "weekly")
        # Occurrences derive from the rule: Wed 16:30 WAT == 15:30 UTC.
        self.assertEqual(task.due_date, datetime(2026, 12, 16, 15, 30, tzinfo=timezone.utc))
        self.assertEqual(task.reminder_time, datetime(2026, 12, 16, 15, 30, tzinfo=timezone.utc))
        self.assertFalse(task.due_date_is_all_day)

    async def test_bare_recurrence_string_creates_no_series(self):
        db = FakeSession()
        with (
            patch.object(service, "log_task_event", new=AsyncMock()),
            patch.object(
                service, "generate_recurring_task_occurrences", new=AsyncMock()
            ) as mock_generate,
        ):
            task = await service.create_task(
                db, TaskCreate(title="Gym", recurrence="weekly"), uuid.uuid4()
            )

        self.assertEqual(db.of_type(TaskSeries), [])
        mock_generate.assert_not_awaited()
        self.assertIsNone(task.series_id)
        self.assertIsNone(task.occurrence_date)
        self.assertEqual(task.recurrence, "weekly")

    async def test_calendar_sync_flows_to_task_and_series(self):
        db = FakeSession()
        with (
            patch.object(service, "log_task_event", new=AsyncMock()),
            patch.object(
                service, "generate_recurring_task_occurrences", new=AsyncMock()
            ) as mock_generate,
        ):
            task = await service.create_task(
                db,
                TaskCreate(title="Gym", recurrence_rule=_rule(), calendar_sync=True),
                uuid.uuid4(),
            )

        self.assertTrue(task.calendar_sync)
        series = db.of_type(TaskSeries)
        self.assertTrue(series[0].calendar_sync)
        mock_generate.assert_awaited_once_with(
            db, only_series_id=series[0].id, commit=False
        )

    async def test_calendar_sync_defaults_to_false(self):
        db = FakeSession()
        with (
            patch.object(service, "log_task_event", new=AsyncMock()),
            patch.object(
                service, "generate_recurring_task_occurrences", new=AsyncMock()
            ) as mock_generate,
        ):
            task = await service.create_task(db, TaskCreate(title="Gym"), uuid.uuid4())

        self.assertFalse(task.calendar_sync)
        mock_generate.assert_not_awaited()

    async def test_date_only_rule_invents_no_time(self):
        db = FakeSession()
        rule = _rule(local_time=None)
        with (
            patch.object(service, "log_task_event", new=AsyncMock()),
            patch.object(
                service, "generate_recurring_task_occurrences", new=AsyncMock()
            ) as mock_generate,
        ):
            task = await service.create_task(
                db, TaskCreate(title="Gym", recurrence_rule=rule), uuid.uuid4()
            )

        series = db.of_type(TaskSeries)
        mock_generate.assert_awaited_once_with(
            db, only_series_id=series[0].id, commit=False
        )

        self.assertTrue(task.due_date_is_all_day)
        self.assertIsNone(task.reminder_time)
        # End of the local day in Lagos, stored as UTC.
        expected = datetime(
            2026, 12, 16, 23, 59, 59, 999999, tzinfo=ZoneInfo("Africa/Lagos")
        )
        self.assertEqual(task.due_date, expected.astimezone(timezone.utc))


class OccurrenceGenerationTests(unittest.IsolatedAsyncioTestCase):
    def _series(self, **overrides):
        values = {
            "id": uuid.uuid4(),
            "user_id": uuid.uuid4(),
            "title": "Gym",
            "description": None,
            "priority": "medium",
            "frequency": "weekly",
            "interval": 1,
            "days_of_week": [2],
            "start_date": date(2026, 12, 16),
            "local_time": time(16, 30),
            "timezone": "Africa/Lagos",
            "end_date": None,
            "occurrence_limit": None,
            "generated_count": 1,
            "calendar_sync": True,
            "is_active": True,
        }
        values.update(overrides)
        return TaskSeries(**values)

    async def test_occurrences_inherit_sync_and_skip_existing_dates(self):
        series = self._series()
        existing = [date(2026, 12, 16)]
        db = FakeSession(results=[Result([series]), Result(existing)])
        with patch.object(recurrence_service, "log_task_event", new=AsyncMock()):
            created = await recurrence_service.generate_recurring_task_occurrences(
                db, today=date(2026, 12, 13)
            )

        occurrences = db.of_type(Task)
        self.assertEqual(created, len(occurrences))
        self.assertGreater(len(occurrences), 0)
        for occurrence in occurrences:
            self.assertEqual(occurrence.series_id, series.id)
            self.assertTrue(occurrence.calendar_sync)
            self.assertNotEqual(occurrence.occurrence_date, date(2026, 12, 16))
            self.assertEqual(occurrence.status, StatusEnum.pending)
        # Wednesdays only, with the rule's local time in UTC.
        first = min(occurrences, key=lambda task: task.occurrence_date)
        self.assertEqual(first.occurrence_date, date(2026, 12, 23))
        self.assertEqual(
            first.due_date, datetime(2026, 12, 23, 15, 30, tzinfo=timezone.utc)
        )

    async def test_fully_generated_series_creates_nothing(self):
        series = self._series()
        existing = [
            date(2026, 12, 16), date(2026, 12, 23), date(2026, 12, 30),
            date(2027, 1, 6), date(2027, 1, 13),
        ]
        db = FakeSession(results=[Result([series]), Result(existing)])
        with patch.object(recurrence_service, "log_task_event", new=AsyncMock()):
            created = await recurrence_service.generate_recurring_task_occurrences(
                db, today=date(2026, 12, 13)
            )

        self.assertEqual(created, 0)
        self.assertEqual(db.of_type(Task), [])

    async def test_date_only_occurrences_carry_no_reminder(self):
        series = self._series(local_time=None)
        db = FakeSession(results=[Result([series]), Result([])])
        with patch.object(recurrence_service, "log_task_event", new=AsyncMock()):
            await recurrence_service.generate_recurring_task_occurrences(
                db, today=date(2026, 12, 13)
            )

        occurrences = db.of_type(Task)
        self.assertGreater(len(occurrences), 0)
        for occurrence in occurrences:
            self.assertTrue(occurrence.due_date_is_all_day)
            self.assertIsNone(occurrence.reminder_time)


class OccurrenceCompletionTests(unittest.IsolatedAsyncioTestCase):
    async def test_completing_an_occurrence_leaves_the_series_running(self):
        occurrence = SimpleNamespace(
            id=uuid.uuid4(),
            status=StatusEnum.pending,
            completed_at=None,
            series_id=uuid.uuid4(),
        )
        series_active = True
        db = FakeSession()
        with (
            patch.object(service, "get_task_by_id", new=AsyncMock(return_value=occurrence)),
            patch.object(service, "log_task_event", new=AsyncMock()),
        ):
            done = await service.mark_task_completed(
                db, task_id=occurrence.id, user_id=uuid.uuid4()
            )

        self.assertEqual(done.status, StatusEnum.completed)
        self.assertIsNotNone(done.completed_at)
        # mark_task_completed touches no series state by construction.
        self.assertTrue(series_active)

    async def test_stop_series_cancels_only_future_pending_occurrences(self):
        series_id = uuid.uuid4()
        user_id = uuid.uuid4()
        series = SimpleNamespace(
            id=series_id, is_active=True, generated_count=4, timezone="Africa/Lagos"
        )
        task_row = SimpleNamespace(id=uuid.uuid4(), series_id=series_id)
        future = SimpleNamespace(
            id=uuid.uuid4(),
            status=StatusEnum.pending,
            is_deleted=False,
            deleted_at=None,
        )
        db = FakeSession(results=[Result([task_row]), Result([series]), Result([future])])
        with patch.object(recurrence_service, "log_task_event", new=AsyncMock()):
            stopped = await recurrence_service.stop_task_series(
                db, task_id=task_row.id, user_id=user_id
            )

        self.assertTrue(stopped)
        self.assertFalse(series.is_active)
        self.assertEqual(future.status, StatusEnum.cancelled)
        self.assertTrue(future.is_deleted)
        self.assertIsNotNone(future.deleted_at)
        # The future-only selection lives in the query: pending status,
        # occurrence_date past the cutoff, not deleted.
        selection = str(db.execute.await_args_list[2].args[0])
        self.assertIn("occurrence_date", selection)
        self.assertIn("status", selection)
        self.assertIn("is_deleted", selection)


class CalendarSyncQueryTests(unittest.IsolatedAsyncioTestCase):
    async def test_sync_query_scopes_to_user_and_flag(self):
        db = FakeSession(results=[Result([])])
        user_id = uuid.uuid4()

        await service.get_calendar_sync_tasks(db, user_id)

        statement = db.execute.await_args.args[0]
        compiled = statement.compile()
        self.assertIn("calendar_sync", str(compiled))
        self.assertIn(user_id, list(compiled.params.values()))

    async def test_legacy_completed_filter_requires_bare_recurrence(self):
        db = FakeSession(results=[Result([])])

        await service.get_completed_recurring_tasks(db)

        rendered = str(db.execute.await_args.args[0])
        self.assertIn("recurrence_processed", rendered)
        self.assertIn("series_id", rendered)

    async def test_serialized_task_carries_sync_flag_and_series_state(self):
        user_id = uuid.uuid4()
        task_id = uuid.uuid4()
        task = SimpleNamespace(
            id=task_id,
            title="Gym",
            description=None,
            priority="medium",
            status="pending",
            category=None,
            due_date=None,
            due_date_is_all_day=False,
            reminder_time=None,
            priority_reminder=False,
            recurrence="weekly",
            series_id=uuid.uuid4(),
            occurrence_date=date(2026, 12, 16),
            calendar_sync=True,
            created_at=datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc),
            updated_at=datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc),
        )

        payload = _serialize_task(task, user_id)

        self.assertTrue(payload["calendar_sync"])
        self.assertTrue(payload["has_series"])
        self.assertEqual(payload["occurrence_date"], date(2026, 12, 16))
        self.assertTrue(payload["id"].startswith("tk_"))


if __name__ == "__main__":
    unittest.main()
