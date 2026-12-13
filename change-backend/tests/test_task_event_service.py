import os
import unittest
import uuid
from contextlib import AbstractAsyncContextManager
from types import SimpleNamespace
from datetime import date, datetime, time, timezone
from unittest.mock import AsyncMock, Mock, patch
from sqlalchemy.exc import IntegrityError

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from app.tasks.models import (  # noqa: E402
    StatusEnum,
    TaskEvent,
    TaskEventOutbox,
    TaskEventType,
)
from app.tasks.task_event_service import deliver_task_event_outbox, log_task_event  # noqa: E402
from app.tasks import service as task_service  # noqa: E402
from app.tasks.service import get_undated_tasks, record_overdue_task_events, snooze_task, get_overdue_tasks  # noqa: E402


class FakeSavepoint(AbstractAsyncContextManager):
    def __init__(self, session):
        self.session = session
        self.start = 0

    async def __aenter__(self):
        self.start = len(self.session.pending_events)
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        if exc_type is not None:
            del self.session.pending_events[self.start :]
        return False


class FakeSession:
    def __init__(
        self,
        flush_error=None,
        execute_side_effect=None,
        commit_error=None,
        rollback_callback=None,
    ):
        self.flush_error = flush_error
        self.commit_error = commit_error
        self.rollback_callback = rollback_callback
        self.rollback_calls = 0
        self.commit_calls = 0
        self.pending_events = []
        self.committed_events = []
        self.task_completed = False
        self.execute = AsyncMock(
            side_effect=execute_side_effect,
            return_value=Mock(scalar_one_or_none=Mock(return_value=None)),
        )
        self.deleted = []

    def begin_nested(self):
        return FakeSavepoint(self)

    def add(self, event):
        self.pending_events.append(event)

    async def delete(self, item):
        self.deleted.append(item)

    async def flush(self):
        if self.flush_error and self.pending_events:
            raise self.flush_error

    async def commit(self):
        if self.commit_error is not None:
            raise self.commit_error
        self.commit_calls += 1
        self.committed_events.extend(self.pending_events)
        self.pending_events.clear()

    async def rollback(self):
        self.rollback_calls += 1
        self.pending_events.clear()
        self.task_completed = False
        if self.rollback_callback:
            self.rollback_callback()


class TaskEventServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_undated_task_query_returns_pending_and_in_progress_tasks_without_a_due_date(
        self,
    ):
        expected_tasks = [SimpleNamespace(id=uuid.uuid4())]
        result = Mock()
        result.scalars.return_value.all.return_value = expected_tasks
        db = SimpleNamespace(execute=AsyncMock(return_value=result))
        user_id = uuid.uuid4()

        tasks = await get_undated_tasks(db, user_id)

        self.assertEqual(tasks, expected_tasks)
        statement = str(db.execute.await_args.args[0])
        self.assertIn("tasks.user_id = :user_id_1", statement)
        self.assertIn("tasks.is_deleted IS false", statement)
        self.assertIn("tasks.status IN ", statement)
        self.assertNotIn("tasks.status = :status_1", statement)
        self.assertIn("tasks.due_date IS NULL", statement)

    async def test_event_is_pending_for_callers_commit(self):
        session = FakeSession()
        user_id = uuid.uuid4()
        task_id = uuid.uuid4()

        await log_task_event(
            session,
            user_id=user_id,
            task_id=task_id,
            event_type=TaskEventType.RESCHEDULED,
            metadata={"old_due": None, "new_due": "2026-10-01T09:00:00+00:00"},
        )

        self.assertEqual(len(session.pending_events), 1)
        event = session.pending_events[0]
        self.assertIsInstance(event, TaskEventOutbox)
        self.assertEqual(event.user_id, user_id)
        self.assertEqual(event.task_id, task_id)
        self.assertEqual(event.event_type, "rescheduled")
        self.assertEqual(event.event_metadata["old_due"], None)
        self.assertIsNotNone(event.occurred_at)
        session.execute.assert_not_awaited()
        await session.commit()
        self.assertEqual(session.committed_events, [event])

    async def test_event_insert_failure_rolls_back_the_callers_transaction(self):
        session = FakeSession(
            flush_error=RuntimeError("simulated task event outbox insert failure")
        )
        session.task_completed = True

        with self.assertRaisesRegex(RuntimeError, "outbox insert failure"):
            await log_task_event(
                session,
                user_id=uuid.uuid4(),
                task_id=uuid.uuid4(),
                event_type=TaskEventType.COMPLETED,
            )

        self.assertFalse(session.task_completed)
        self.assertEqual(session.committed_events, [])
        self.assertEqual(session.pending_events, [])
        self.assertEqual(session.rollback_calls, 1)
        session.execute.assert_not_awaited()

    async def test_task_completion_serializes_and_records_only_the_transition(self):
        task = SimpleNamespace(
            id=uuid.uuid4(),
            status=StatusEnum.pending,
            completed_at=None,
        )
        user_id = uuid.uuid4()
        session = FakeSession()

        with patch.object(
            task_service, "get_task_by_id", new=AsyncMock(return_value=task)
        ) as get_task, patch.object(
            task_service, "log_task_event", new_callable=AsyncMock
        ) as log_event:
            first = await task_service.mark_task_completed(
                session, task.id, user_id
            )
            second = await task_service.mark_task_completed(
                session, task.id, user_id
            )

        self.assertIs(first, task)
        self.assertIs(second, task)
        self.assertEqual(task.status, StatusEnum.completed)
        self.assertIsNotNone(task.completed_at)
        self.assertEqual(log_event.await_count, 1)
        self.assertEqual(
            [call.kwargs["for_update"] for call in get_task.await_args_list],
            [True, True],
        )
        self.assertEqual(len(session.committed_events), 0)
        self.assertEqual(session.commit_calls, 2)

    async def test_failed_completion_event_rolls_back_task_and_does_not_commit(self):
        task = SimpleNamespace(
            id=uuid.uuid4(),
            status=StatusEnum.pending,
            completed_at=None,
        )
        user_id = uuid.uuid4()

        def rollback_task():
            task.status = StatusEnum.pending
            task.completed_at = None

        session = FakeSession(
            flush_error=RuntimeError("simulated outbox insert failure"),
            rollback_callback=rollback_task,
        )
        with patch.object(
            task_service, "get_task_by_id", new=AsyncMock(return_value=task)
        ) as get_task:
            with self.assertRaisesRegex(RuntimeError, "outbox insert failure"):
                await task_service.mark_task_completed(
                    session, task.id, user_id
                )

        self.assertEqual(task.status, StatusEnum.pending)
        self.assertIsNone(task.completed_at)
        self.assertEqual(get_task.await_args.kwargs["for_update"], True)
        self.assertEqual(session.rollback_calls, 1)
        self.assertEqual(session.commit_calls, 0)

    async def test_duplicate_event_conflict_is_swallowed_for_retry_safety(self):
        session = FakeSession(
            flush_error=IntegrityError(
                "insert",
                {},
                SimpleNamespace(
                    constraint_name="uq_task_event_outbox_overdue_deadline"
                ),
            ),
        )

        await log_task_event(
            session,
            user_id=uuid.uuid4(),
            task_id=uuid.uuid4(),
            event_type=TaskEventType.OVERDUE,
            metadata={"due_date": "2026-09-01T00:00:00+00:00"},
        )

        self.assertEqual(session.pending_events, [])

    def test_database_has_unique_indexes_for_retryable_events(self):
        event_index_names = {index.name for index in TaskEvent.__table__.indexes}
        outbox_index_names = {index.name for index in TaskEventOutbox.__table__.indexes}
        self.assertIn("uq_task_events_overdue_deadline", event_index_names)
        self.assertIn("uq_task_events_reminder_open_notification", event_index_names)
        self.assertIn("uq_task_event_outbox_overdue_deadline", outbox_index_names)
        self.assertIn("uq_task_event_outbox_reminder_open_notification", outbox_index_names)

    async def test_outbox_delivery_moves_event_and_removes_queue_item(self):
        queued = TaskEventOutbox(
            id=uuid.uuid4(),
            task_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            event_type="created",
            occurred_at=datetime.now(timezone.utc),
            event_metadata={"source": "test"},
        )
        queued_result = Mock()
        queued_result.scalars.return_value.all.return_value = [queued]
        db = FakeSession(execute_side_effect=[queued_result])

        delivered = await deliver_task_event_outbox(db)

        self.assertEqual(delivered, 1)
        self.assertEqual(db.deleted, [queued])
        self.assertIsInstance(db.committed_events[0], TaskEvent)
        self.assertEqual(db.committed_events[0].id, queued.id)
        self.assertNotIn(
            "statement_timeout",
            " ".join(str(call.args[0]) for call in db.execute.await_args_list),
        )

    async def test_failed_outbox_delivery_keeps_entry_for_retry(self):
        queued = TaskEventOutbox(
            id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            event_type="created",
            occurred_at=datetime.now(timezone.utc),
            event_metadata={},
        )
        queued_result = Mock()
        queued_result.scalars.return_value.all.return_value = [queued]
        db = FakeSession(
            flush_error=RuntimeError("simulated task_events insert failure"),
            execute_side_effect=[queued_result],
        )

        delivered = await deliver_task_event_outbox(db)

        self.assertEqual(delivered, 0)
        self.assertEqual(db.deleted, [])
        self.assertEqual(queued.attempts, 1)
        self.assertEqual(queued.last_error, "RuntimeError")
        self.assertIsNotNone(queued.last_attempted_at)
        order_clause = str(db.execute.await_args_list[0].args[0]).lower()
        self.assertIn("coalesce(task_event_outbox.last_attempted_at", order_clause)

    async def test_final_commit_failure_is_not_reported_as_delivered(self):
        queued = TaskEventOutbox(
            id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            event_type="created",
            occurred_at=datetime.now(timezone.utc),
            event_metadata={},
        )
        queued_result = Mock()
        queued_result.scalars.return_value.all.return_value = [queued]
        db = FakeSession(
            execute_side_effect=[queued_result],
            commit_error=RuntimeError("commit failed"),
        )

        with self.assertRaisesRegex(RuntimeError, "commit failed"):
            await deliver_task_event_outbox(db)

    async def test_overdue_processor_skips_a_deadline_already_recorded(self):
        task_id = uuid.uuid4()
        due_date = datetime(2026, 9, 1, tzinfo=timezone.utc)
        task = SimpleNamespace(id=task_id, user_id=uuid.uuid4(), due_date=due_date)
        task_result = Mock()
        task_result.scalars.return_value.all.return_value = [task]
        event_result = Mock()
        event_result.all.return_value = [(task_id, due_date.isoformat())]
        db = SimpleNamespace(
            execute=AsyncMock(side_effect=[task_result, event_result, event_result]),
            commit=AsyncMock(),
        )

        with patch("app.tasks.service.log_task_event", new_callable=AsyncMock) as log_event:
            recorded = await record_overdue_task_events(db)

        self.assertEqual(recorded, 0)
        log_event.assert_not_awaited()
        db.commit.assert_awaited_once()

    async def test_overdue_processor_records_a_new_deadline(self):
        task_id = uuid.uuid4()
        user_id = uuid.uuid4()
        due_date = datetime(2026, 9, 1, tzinfo=timezone.utc)
        task = SimpleNamespace(id=task_id, user_id=user_id, due_date=due_date)
        task_result = Mock()
        task_result.scalars.return_value.all.return_value = [task]
        event_result = Mock()
        event_result.all.return_value = []
        db = SimpleNamespace(
            execute=AsyncMock(side_effect=[task_result, event_result, event_result]),
            commit=AsyncMock(),
        )

        with patch("app.tasks.service.log_task_event", new_callable=AsyncMock) as log_event:
            recorded = await record_overdue_task_events(db)

        self.assertEqual(recorded, 1)
        log_event.assert_awaited_once_with(
            db,
            user_id=user_id,
            task_id=task_id,
            event_type=TaskEventType.OVERDUE,
            metadata={"due_date": due_date.isoformat()},
        )



class SnoozeTaskDueDateTests(unittest.IsolatedAsyncioTestCase):
    """Tests for the due_date-forwarding logic in snooze_task."""

    def _make_task(self, due_date: datetime | None):
        task = SimpleNamespace(
            id=uuid.uuid4(),
            due_date=due_date,
            reminder_time=None,
            is_reminder_sent=False,
        )
        return task

    def _make_db(self, task, tz_name: str | None):
        """Minimal fake session for snooze_task."""
        task_result = Mock()
        task_result.scalar_one_or_none.return_value = task
        tz_result = Mock()
        tz_result.scalar_one_or_none.return_value = tz_name

        # snooze_task calls get_task_by_id (patched separately) then
        # db.execute for the timezone query.
        db = SimpleNamespace(
            execute=AsyncMock(return_value=tz_result),
            commit=AsyncMock(),
            flush=AsyncMock(),
            refresh=AsyncMock(),
        )
        return db

    async def test_snooze_same_day_does_not_move_due_date(self):
        # due_date and new reminder are both on 2026-10-01 Africa/Lagos
        tz = "Africa/Lagos"  # UTC+1
        due = datetime(2026, 10, 1, 22, 59, 59, tzinfo=timezone.utc)  # 23:59 Lagos
        task = self._make_task(due)
        db = self._make_db(task, tz)
        # reminder moves to 21:00 UTC = 22:00 Lagos — still Oct 1
        snoozed_until = datetime(2026, 10, 1, 21, 0, 0, tzinfo=timezone.utc)

        with patch("app.tasks.service.log_task_event", new_callable=AsyncMock) as log_event:
            with patch("app.tasks.service.get_task_by_id", new_callable=AsyncMock, return_value=task):
                await snooze_task(db, task.id, uuid.uuid4(), snoozed_until)

        self.assertEqual(task.due_date, due)  # unchanged
        event_types = [call.kwargs["event_type"] for call in log_event.await_args_list]
        self.assertNotIn(TaskEventType.DEADLINE_CHANGED, event_types)
        self.assertIn(TaskEventType.NOT_NOW, event_types)

    async def test_snooze_to_later_day_moves_due_date(self):
        tz = "Africa/Lagos"  # UTC+1
        due = datetime(2026, 10, 1, 22, 59, 59, tzinfo=timezone.utc)  # Oct 1 Lagos
        task = self._make_task(due)
        db = self._make_db(task, tz)
        # reminder moves to Oct 2 09:00 Lagos = Oct 2 08:00 UTC
        snoozed_until = datetime(2026, 10, 2, 8, 0, 0, tzinfo=timezone.utc)

        with patch("app.tasks.service.log_task_event", new_callable=AsyncMock) as log_event:
            with patch("app.tasks.service.get_task_by_id", new_callable=AsyncMock, return_value=task):
                await snooze_task(db, task.id, uuid.uuid4(), snoozed_until)

        # due_date should be 23:59:59.999 Oct 2 Lagos = 22:59:59.999 UTC
        from zoneinfo import ZoneInfo
        expected_due_local = datetime(2026, 10, 2, 23, 59, 59, 999000, tzinfo=ZoneInfo(tz))
        expected_due_utc = expected_due_local.astimezone(timezone.utc)
        self.assertEqual(task.due_date, expected_due_utc)

        event_types = [call.kwargs["event_type"] for call in log_event.await_args_list]
        self.assertIn(TaskEventType.DEADLINE_CHANGED, event_types)
        self.assertIn(TaskEventType.NOT_NOW, event_types)
        # DEADLINE_CHANGED must come before NOT_NOW
        self.assertLess(
            event_types.index(TaskEventType.DEADLINE_CHANGED),
            event_types.index(TaskEventType.NOT_NOW),
        )

    async def test_snooze_no_due_date_task_stays_without_due_date(self):
        task = self._make_task(None)
        db = self._make_db(task, "Africa/Lagos")
        snoozed_until = datetime(2026, 10, 5, 8, 0, 0, tzinfo=timezone.utc)

        with patch("app.tasks.service.log_task_event", new_callable=AsyncMock) as log_event:
            with patch("app.tasks.service.get_task_by_id", new_callable=AsyncMock, return_value=task):
                await snooze_task(db, task.id, uuid.uuid4(), snoozed_until)

        self.assertIsNone(task.due_date)
        event_types = [call.kwargs["event_type"] for call in log_event.await_args_list]
        self.assertNotIn(TaskEventType.DEADLINE_CHANGED, event_types)


class OverdueTasksResponseTests(unittest.IsolatedAsyncioTestCase):
    """Tests for the count+limit shape of get_overdue_tasks."""

    async def test_overdue_returns_count_and_tasks(self):
        task = SimpleNamespace(id=uuid.uuid4(), due_date=datetime(2026, 9, 1, tzinfo=timezone.utc))
        count_result = Mock(scalar_one=Mock(return_value=3))
        tasks_result = Mock()
        tasks_result.scalars.return_value.all.return_value = [task]
        db = SimpleNamespace(execute=AsyncMock(side_effect=[count_result, tasks_result]))

        result = await get_overdue_tasks(db, uuid.uuid4(), "Africa/Lagos", limit=20)

        self.assertEqual(result["count"], 3)
        self.assertEqual(result["tasks"], [task])

    async def test_overdue_default_limit_is_20(self):
        count_result = Mock(scalar_one=Mock(return_value=0))
        tasks_result = Mock()
        tasks_result.scalars.return_value.all.return_value = []
        db = SimpleNamespace(execute=AsyncMock(side_effect=[count_result, tasks_result]))

        await get_overdue_tasks(db, uuid.uuid4())

        # Second execute call is the tasks query; check LIMIT appears in its SQL.
        tasks_call_sql = str(db.execute.await_args_list[1].args[0])
        self.assertIn("LIMIT", tasks_call_sql.upper())

    async def test_overdue_empty_returns_zero_count(self):
        count_result = Mock(scalar_one=Mock(return_value=0))
        tasks_result = Mock()
        tasks_result.scalars.return_value.all.return_value = []
        db = SimpleNamespace(execute=AsyncMock(side_effect=[count_result, tasks_result]))

        result = await get_overdue_tasks(db, uuid.uuid4(), limit=20)

        self.assertEqual(result["count"], 0)
        self.assertEqual(result["tasks"], [])


if __name__ == "__main__":
    unittest.main()
