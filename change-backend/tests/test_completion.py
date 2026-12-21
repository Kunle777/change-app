import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from app.ai import action_service  # noqa: E402
from app.ai import service as ai_service  # noqa: E402
from app.ai import tool_executor  # noqa: E402
from app.tasks import service as task_service  # noqa: E402
from app.tasks.models import StatusEnum  # noqa: E402
from app.tasks.schemas import TaskUpdate  # noqa: E402


class FakeSession:
    def __init__(self, result=None):
        self.execute = AsyncMock(return_value=SimpleNamespace(
            scalar_one_or_none=Mock(return_value=result)
        ))
        self.add = Mock()
        self.flush = AsyncMock()
        self.refresh = AsyncMock()
        self.commit = AsyncMock()
        self.rollback = AsyncMock()


def _user():
    return SimpleNamespace(id=uuid.uuid4(), last_active_timezone="Africa/Lagos")


def _task(**overrides):
    values = {
        "id": uuid.uuid4(),
        "title": "Database Assignment",
        "status": StatusEnum.pending,
        "is_deleted": False,
        "completed_at": None,
        "due_date": None,
        "reminder_time": None,
        "is_reminder_sent": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _expected_state(task):
    return {"title": task.title, "status": task.status.name.lower()}


def _coaching(**overrides):
    values = dict(
        allow_tools=True,
        allowed_tool_names=frozenset({"complete_task"}),
        plan=SimpleNamespace(action_intent=True),
    )
    values.update(overrides)
    return SimpleNamespace(**values)


class CompleteValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_complete_stages_proposal_with_expected_state(self):
        task = _task()
        with patch.object(
            tool_executor, "find_tasks_by_name", new=AsyncMock(return_value=[task])
        ):
            normalized, summary = await tool_executor.validate_confirmation_tool(
                FakeSession(), _user(), "complete_task", {"task_name": task.title}
            )
        self.assertEqual(normalized["task_id"], str(task.id))
        self.assertEqual(normalized["_expected_state"], _expected_state(task))
        self.assertEqual(summary, f'Mark "{task.title}" as completed?')
        # The staged proposal carries the opaque reference only, never raw IDs in prose.
        self.assertNotIn(str(task.id), summary)

    async def test_complete_rejects_invalid_task_id(self):
        with self.assertRaises(ValueError):
            await tool_executor.validate_confirmation_tool(
                FakeSession(), _user(), "complete_task", {"task_id": "not-a-uuid"}
            )

    async def test_complete_unknown_or_foreign_task_returns_not_found(self):
        service = SimpleNamespace(get_task_by_id=AsyncMock(return_value=None))
        with patch.object(tool_executor, "task_service", service):
            result = await tool_executor.validate_confirmation_tool(
                FakeSession(), _user(), "complete_task", {"task_id": str(uuid.uuid4())}
            )
        self.assertEqual(result, {"status": "not_found"})

    async def test_complete_already_completed_task_returns_not_found(self):
        done = _task(status=StatusEnum.completed, completed_at=datetime.now(timezone.utc))
        service = SimpleNamespace(get_task_by_id=AsyncMock(return_value=done))
        with patch.object(tool_executor, "task_service", service):
            result = await tool_executor.validate_confirmation_tool(
                FakeSession(), _user(), "complete_task", {"task_id": str(done.id)}
            )
        self.assertEqual(result, {"status": "not_found"})

    async def test_complete_missing_open_match_returns_not_found(self):
        with patch.object(
            tool_executor, "find_tasks_by_name", new=AsyncMock(return_value=[])
        ):
            result = await tool_executor.validate_confirmation_tool(
                FakeSession(), _user(), "complete_task", {"task_name": "No such task"}
            )
        self.assertEqual(result, {"status": "not_found"})

    async def test_complete_ambiguous_matches_return_id_free_candidates(self):
        first = _task(
            title="Write report",
            due_date=datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc),
            due_date_is_all_day=False,
        )
        second = _task(title="Write report draft", due_date=None)
        with patch.object(
            tool_executor, "find_tasks_by_name", new=AsyncMock(return_value=[first, second])
        ):
            result = await tool_executor.validate_confirmation_tool(
                FakeSession(), _user(), "complete_task", {"task_name": "Write report"}
            )
        self.assertEqual(result["status"], "ambiguous")
        self.assertEqual(len(result["candidates"]), 2)
        for candidate in result["candidates"]:
            self.assertNotIn("task_id", candidate)
            self.assertNotIn("id", candidate)

    async def test_complete_stale_expected_state_is_rejected(self):
        task = _task()
        service = SimpleNamespace(get_task_by_id=AsyncMock(return_value=task))
        with patch.object(tool_executor, "task_service", service):
            result = await tool_executor.validate_confirmation_tool(
                FakeSession(),
                _user(),
                "complete_task",
                {
                    "task_id": str(task.id),
                    "_expected_state": {"title": "Renamed meanwhile", "status": "pending"},
                },
                is_pending=True,
            )
        self.assertEqual(result["status"], "stale")

    async def test_complete_rejects_unexpected_arguments(self):
        with self.assertRaises(ValueError):
            await tool_executor.validate_confirmation_tool(
                FakeSession(),
                _user(),
                "complete_task",
                {"task_name": "Database Assignment", "due_date": "2026-12-13"},
            )


class CompleteGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_text_shaped_completion_never_recovers(self):
        with patch.object(
            action_service, "handle_tool_call", new=AsyncMock()
        ) as handle:
            recovered = await ai_service._recover_text_action(
                FakeSession(),
                _user(),
                uuid.uuid4(),
                '{"name": "complete_task", "args": {"task_name": "Old"}}',
                _coaching(),
            )
        self.assertIsNone(recovered)
        handle.assert_not_awaited()

    async def test_model_completion_claim_is_filtered(self):
        filtered = ai_service._safe_model_response(
            'Done — I marked "Database Assignment" as completed.',
            action_requested=True,
        )
        self.assertIn("haven't changed anything yet", filtered)
        filtered = ai_service._safe_model_response(
            "I have completed the task for you.",
            action_requested=True,
        )
        self.assertIn("haven't changed anything yet", filtered)
        benign = ai_service._safe_model_response(
            "Finishing one small step today would be real progress.",
            action_requested=True,
        )
        self.assertIn("Finishing one small step", benign)

    async def test_completed_narrative_names_the_task(self):
        self.assertEqual(
            ai_service._action_response({"status": "completed", "title": "Database Assignment"}),
            'Done — I marked "Database Assignment" as completed.',
        )
        self.assertEqual(
            ai_service._action_response({"status": "completed"}),
            "Done — I marked the task as completed.",
        )


class CompleteExecutionTests(unittest.IsolatedAsyncioTestCase):
    def _pending(self, **overrides):
        values = dict(
            id=uuid.uuid4(),
            status="pending",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            tool_name="complete_task",
            arguments={},
            outcome=None,
        )
        values.update(overrides)
        return SimpleNamespace(**values)

    async def test_execute_marks_completed_without_committing(self):
        task = _task()
        done = _task(
            id=task.id,
            title=task.title,
            status=StatusEnum.completed,
            completed_at=datetime.now(timezone.utc),
        )
        service = SimpleNamespace(
            get_task_by_id=AsyncMock(return_value=task),
            mark_task_completed=AsyncMock(return_value=done),
        )
        db = FakeSession()
        user = _user()
        with patch.object(tool_executor, "task_service", service):
            outcome = await tool_executor.execute_tool(
                db,
                user,
                "complete_task",
                {"task_id": str(task.id), "_expected_state": _expected_state(task)},
                from_pending=True,
            )
        self.assertEqual(outcome["status"], "completed")
        self.assertEqual(outcome["task_id"], str(task.id))
        self.assertEqual(outcome["title"], task.title)
        service.mark_task_completed.assert_awaited_once_with(
            db, task_id=task.id, user_id=user.id, commit=False,
        )
        db.commit.assert_not_awaited()

    async def test_confirm_commits_once_and_keeps_task_id_for_client_cancel(self):
        task_id = str(uuid.uuid4())
        pending = self._pending(arguments={"task_id": task_id})
        db = FakeSession(pending)
        with patch.object(
            action_service,
            "execute_tool",
            new=AsyncMock(
                return_value={
                    "status": "completed",
                    "task_id": task_id,
                    "title": "Database Assignment",
                }
            ),
        ) as execute:
            result = await action_service.confirm_pending_action(db, _user(), pending.id)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["task_id"], task_id)
        self.assertEqual(pending.status, "confirmed")
        execute.assert_awaited_once()
        db.commit.assert_awaited_once()
        db.rollback.assert_not_awaited()

    async def test_reject_never_executes(self):
        pending = self._pending()
        db = FakeSession(pending)
        with patch.object(
            action_service, "execute_tool", new=AsyncMock()
        ) as execute:
            result = await action_service.reject_pending_action(db, _user(), pending.id)
        self.assertEqual(result, {"status": "rejected"})
        self.assertEqual(pending.status, "rejected")
        execute.assert_not_awaited()

    async def test_repeated_confirm_executes_only_once(self):
        pending = self._pending(
            status="confirmed",
            outcome={"status": "completed", "task_id": str(uuid.uuid4())},
        )
        db = FakeSession(pending)
        with patch.object(
            action_service, "execute_tool", new=AsyncMock()
        ) as execute:
            result = await action_service.confirm_pending_action(db, _user(), pending.id)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["already_resolved"])
        execute.assert_not_awaited()
        db.commit.assert_not_awaited()

    async def test_execute_error_rolls_back_and_keeps_action_pending(self):
        pending = self._pending()
        db = FakeSession(pending)
        with patch.object(
            action_service,
            "execute_tool",
            new=AsyncMock(return_value={"status": "error", "reason": "verify failed"}),
        ):
            result = await action_service.confirm_pending_action(db, _user(), pending.id)
        self.assertEqual(
            result,
            {
                "status": "error",
                "error_code": "backend_unavailable",
                "reason": "verify failed",
                "retryable": True,
            },
        )
        self.assertEqual(pending.status, "pending")
        db.rollback.assert_awaited_once()
        db.commit.assert_not_awaited()

    async def test_execute_exception_rolls_back_and_raises(self):
        pending = self._pending()
        db = FakeSession(pending)
        with patch.object(
            action_service,
            "execute_tool",
            new=AsyncMock(side_effect=RuntimeError("db offline")),
        ):
            with self.assertRaises(RuntimeError):
                await action_service.confirm_pending_action(db, _user(), pending.id)
        db.rollback.assert_awaited_once()
        db.commit.assert_not_awaited()

    async def test_completion_failure_returns_error(self):
        task = _task()
        service = SimpleNamespace(
            get_task_by_id=AsyncMock(return_value=task),
            mark_task_completed=AsyncMock(return_value=None),
        )
        with patch.object(tool_executor, "task_service", service):
            outcome = await tool_executor.execute_tool(
                FakeSession(),
                _user(),
                "complete_task",
                {"task_id": str(task.id), "_expected_state": _expected_state(task)},
                from_pending=True,
            )
        self.assertEqual(outcome["status"], "error")


class GenericTaskUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_generic_completion_sets_timestamp_and_records_event(self):
        task = _task()
        user_id = _user().id
        db = FakeSession()
        with patch.object(
            task_service, "get_task_by_id", new=AsyncMock(return_value=task)
        ) as get_task, patch.object(
            task_service, "log_task_event", new=AsyncMock()
        ) as log_event:
            result = await task_service.update_task(
                db,
                task.id,
                TaskUpdate(status=StatusEnum.completed),
                user_id,
            )

        self.assertIs(result, task)
        self.assertEqual(task.status, StatusEnum.completed)
        self.assertIsNotNone(task.completed_at)
        get_task.assert_awaited_once_with(
            db, task.id, user_id, for_update=True
        )
        log_event.assert_awaited_once()
        db.commit.assert_awaited_once()

    async def test_reopening_task_clears_completion_timestamp(self):
        task = _task(
            status=StatusEnum.completed,
            completed_at=datetime.now(timezone.utc),
        )
        with patch.object(
            task_service, "get_task_by_id", new=AsyncMock(return_value=task)
        ), patch.object(task_service, "log_task_event", new=AsyncMock()):
            await task_service.update_task(
                FakeSession(),
                task.id,
                TaskUpdate(status=StatusEnum.pending),
                _user().id,
            )

        self.assertEqual(task.status, StatusEnum.pending)
        self.assertIsNone(task.completed_at)

    async def test_completed_legacy_rows_remain_in_task_list_query(self):
        class ListResult:
            def scalars(self):
                return self

            def all(self):
                return []

        db = SimpleNamespace(execute=AsyncMock(return_value=ListResult()))
        await task_service.get_tasks_for_user(db, uuid.uuid4())
        statement = db.execute.await_args.args[0]
        from sqlalchemy.dialects import postgresql

        compiled = str(statement.compile(dialect=postgresql.dialect())).lower()
        self.assertIn("tasks.completed_at is null", compiled)


if __name__ == "__main__":
    unittest.main()
