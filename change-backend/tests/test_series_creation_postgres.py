"""PostgreSQL integration tests for immediate series-window generation.

Creating a recurring series must materialize its upcoming occurrence
window synchronously (same transaction), so calendar dates exist without
waiting for the hourly runner. The runner stays the recovery mechanism:
a later tick must add no duplicates.

Uses the disposable maintenance test database (any migrated scratch DB
whose name contains "test" works):

    $env:SERIES_TEST_DATABASE_URL = 'postgresql://postgres:elvyn_test_pw@127.0.0.1:5433/elvyn_maintenance_test'
    python -m pytest tests/test_series_creation_postgres.py -m postgres_integration -q -p no:cacheprovider

SERIES_TEST_DATABASE_URL falls back to MEMORY_TEST_DATABASE_URL. Run
postgres suites per-file. All row assertions are scoped to the test's
own user; the global-tick test additionally assumes a quiescent
database (no other pending series), like the other suites.
"""

import asyncio
import os
import unittest
import uuid
from datetime import date, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


TEST_DATABASE_URL = os.getenv("SERIES_TEST_DATABASE_URL") or os.getenv(
    "MEMORY_TEST_DATABASE_URL"
)
if TEST_DATABASE_URL:
    parsed_test_url = make_url(TEST_DATABASE_URL)
    if parsed_test_url.drivername in {"postgres", "postgresql"}:
        parsed_test_url = parsed_test_url.set(drivername="postgresql+asyncpg")
    TEST_DATABASE_URL = parsed_test_url.render_as_string(hide_password=False)
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL
TEST_DATABASE_NAME = (
    make_url(TEST_DATABASE_URL).database if TEST_DATABASE_URL else None
)


async def _as_user(db_or_conn, user_id):
    """Declare RLS identity. Required on every transaction touching user tables."""
    await db_or_conn.execute(
        text("SELECT set_config('app.current_user_id', :u, true)"),
        {"u": str(user_id)},
    )


@unittest.skipUnless(
    TEST_DATABASE_URL,
    "Set SERIES_TEST_DATABASE_URL to a disposable, migrated PostgreSQL test database",
)
@pytest.mark.postgres_integration
class SeriesCreationPostgresTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        if not TEST_DATABASE_NAME or "test" not in TEST_DATABASE_NAME.lower():
            self.fail(
                "SERIES_TEST_DATABASE_URL must target a database whose name contains 'test'"
            )

        self.engine = create_async_engine(
            TEST_DATABASE_URL,
            connect_args={"statement_cache_size": 0},
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.user_id = uuid.uuid4()

        async with self.engine.begin() as conn:
            database_name = await conn.scalar(text("SELECT current_database()"))
            if "test" not in database_name.lower():
                self.fail("Refusing to write to a database not named as a test database")
            await _as_user(conn, self.user_id)
            await conn.execute(
                text(
                    "INSERT INTO users (id, personal_memory_enabled, "
                    "ai_processing_enabled, dnd_bypass_enabled) "
                    "VALUES (:id, true, true, false)"
                ),
                {"id": self.user_id},
            )

    async def asyncTearDown(self):
        if not hasattr(self, "engine"):
            return
        async with self.engine.begin() as conn:
            await _as_user(conn, self.user_id)
            for table in (
                "task_events",
                "task_event_outbox",
                "tasks",
                "task_series",
                "checkins",
                "brain_dumps",
                "memory_chunks",
                "memory_index_attempts",
            ):
                await conn.execute(
                    text(f"DELETE FROM {table} WHERE user_id = :user_id"),
                    {"user_id": self.user_id},
                )
            await conn.execute(
                text("DELETE FROM users WHERE id = :user_id"),
                {"user_id": self.user_id},
            )
        await self.engine.dispose()

    def _rule(self, **overrides):
        from app.tasks.schemas import TaskRecurrenceCreate

        today = datetime_now_lagos().date()
        fields = {
            "frequency": "weekly",
            "interval": 1,
            "days_of_week": [today.weekday()],
            "start_date": today,
            "local_time": None,
            "timezone": "Africa/Lagos",
            "end_date": None,
            "occurrence_limit": None,
        }
        fields.update(overrides)
        return TaskRecurrenceCreate(**fields)

    async def _create_series(self, **rule_overrides):
        from app.tasks import service
        from app.tasks.schemas import TaskCreate

        async with self.sessions() as db:
            await _as_user(db, self.user_id)
            task = await service.create_task(
                db,
                TaskCreate(
                    title="Immediate series",
                    priority="medium",
                    recurrence_rule=self._rule(**rule_overrides),
                ),
                self.user_id,
            )
            return task.id

    async def _occurrence_dates(self):
        async with self.engine.begin() as conn:
            await _as_user(conn, self.user_id)
            rows = await conn.execute(
                text(
                    "SELECT occurrence_date FROM tasks "
                    "WHERE user_id = :u AND occurrence_date IS NOT NULL "
                    "ORDER BY occurrence_date"
                ),
                {"u": self.user_id},
            )
            return [row[0] for row in rows.all()]

    async def test_weekly_series_visible_immediately(self):
        from app.tasks import service

        today = datetime_now_lagos().date()
        await self._create_series()

        # Anchor plus one occurrence per following week in the 30-day
        # window, with no runner tick in between.
        expected = [today + timedelta(days=d) for d in (0, 7, 14, 21, 28)]
        self.assertEqual(await self._occurrence_dates(), expected)

        async with self.sessions() as db:
            await _as_user(db, self.user_id)
            in_month = await service.get_task_dates_for_month(
                db, self.user_id, today.year, today.month, "Africa/Lagos"
            )
            for day in expected:
                if day.year == today.year and day.month == today.month:
                    self.assertIn(day.isoformat(), in_month)

    async def test_runner_tick_after_creation_adds_no_duplicates(self):
        from app.tasks.recurrence_service import (
            generate_recurring_task_occurrences,
        )

        await self._create_series()
        before = await self._occurrence_dates()

        async with self.sessions() as db:
            await _as_user(db, self.user_id)
            created = await generate_recurring_task_occurrences(db)

        self.assertEqual(created, 0)
        self.assertEqual(await self._occurrence_dates(), before)

    async def test_end_date_bounds_immediate_window(self):
        today = datetime_now_lagos().date()
        await self._create_series(end_date=today + timedelta(days=10))

        # Start plus one week; the +14 occurrence exceeds the end date.
        self.assertEqual(
            await self._occurrence_dates(),
            [today, today + timedelta(days=7)],
        )

    async def test_multi_weekday_window(self):
        today = datetime_now_lagos().date()
        start = today - timedelta(days=today.weekday())  # back to Monday
        await self._create_series(
            start_date=start, days_of_week=[0, 2, 4], interval=1
        )

        # Anchor always exists; generation fills Mon/Wed/Fri in the
        # [today, today+30] window (independent oracle, not the
        # implementation's own date math).
        expected = sorted(
            {start}
            | {
                today + timedelta(days=d)
                for d in range(0, 31)
                if (today + timedelta(days=d)).weekday() in {0, 2, 4}
            }
        )
        self.assertEqual(await self._occurrence_dates(), expected)

    async def test_biweekly_respects_interval(self):
        today = datetime_now_lagos().date()
        start = today - timedelta(days=today.weekday())  # back to Monday
        await self._create_series(
            start_date=start, days_of_week=[0], interval=2
        )

        # Anchor plus every second Monday inside the window.
        expected = sorted(
            {start}
            | {
                start + timedelta(days=x)
                for x in (0, 14, 28, 42)
                if start + timedelta(days=x) >= today
                and start + timedelta(days=x) <= today + timedelta(days=30)
            }
        )
        self.assertEqual(await self._occurrence_dates(), expected)

    async def test_braindump_conversion_generates_window(self):
        from app.braindump.service import convert_to_task

        today = datetime_now_lagos().date()
        dump_id = uuid.uuid4()
        async with self.engine.begin() as conn:
            await _as_user(conn, self.user_id)
            await conn.execute(
                text(
                    "INSERT INTO brain_dumps (id, user_id, content) "
                    "VALUES (:id, :user_id, :content)"
                ),
                {"id": dump_id, "user_id": self.user_id, "content": "dump"},
            )
        async with self.sessions() as db:
            await _as_user(db, self.user_id)
            created = await convert_to_task(
                db,
                dump_id,
                self.user_id,
                [
                    {
                        "title": "Converted weekly",
                        "priority": "medium",
                        "recurrence_rule": {
                            "frequency": "weekly",
                            "interval": 1,
                            "days_of_week": [today.weekday()],
                            "start_date": today.isoformat(),
                            "timezone": "Africa/Lagos",
                        },
                    }
                ],
            )

        self.assertEqual(len(created), 1)
        expected = [today + timedelta(days=d) for d in (0, 7, 14, 21, 28)]
        self.assertEqual(await self._occurrence_dates(), expected)

    async def test_early_morning_occurrence_renders_on_local_day(self):
        from app.tasks import service

        today = datetime_now_lagos().date()
        # 00:30 Lagos is the previous UTC day: the calendar must still
        # attribute the occurrence to its local date.
        await self._create_series(local_time=time(0, 30))

        async with self.sessions() as db:
            await _as_user(db, self.user_id)
            in_month = await service.get_task_dates_for_month(
                db, self.user_id, today.year, today.month, "Africa/Lagos"
            )
        self.assertIn(today.isoformat(), in_month)

    async def test_single_occurrence_limit_creates_anchor_only(self):
        today = datetime_now_lagos().date()
        await self._create_series(occurrence_limit=1)

        self.assertEqual(await self._occurrence_dates(), [today])
        async with self.engine.begin() as conn:
            await _as_user(conn, self.user_id)
            active = await conn.scalar(
                text("SELECT is_active FROM task_series WHERE user_id = :u"),
                {"u": self.user_id},
            )
        self.assertFalse(active)

    async def test_generation_failure_rolls_back_series(self):
        import app.tasks.recurrence_service as recurrence_service
        from app.tasks import service
        from app.tasks.schemas import TaskCreate

        with patch.object(
            recurrence_service,
            "log_task_event",
            side_effect=RuntimeError("synthetic generation failure"),
        ):
            async with self.sessions() as db:
                await _as_user(db, self.user_id)
                with self.assertRaises(RuntimeError):
                    await service.create_task(
                        db,
                        TaskCreate(
                            title="Doomed series",
                            priority="medium",
                            recurrence_rule=self._rule(),
                        ),
                        self.user_id,
                    )

        async with self.engine.begin() as conn:
            await _as_user(conn, self.user_id)
            for table, column in (
                ("task_series", "id"),
                ("tasks", "id"),
                ("task_event_outbox", "id"),
            ):
                count = await conn.scalar(
                    text(f"SELECT COUNT(*) FROM {table} WHERE user_id = :u"),
                    {"u": self.user_id},
                )
                self.assertEqual(count, 0, f"leftover rows in {table}")


def datetime_now_lagos():
    from datetime import datetime

    return datetime.now(ZoneInfo("Africa/Lagos"))


if __name__ == "__main__":
    unittest.main()
