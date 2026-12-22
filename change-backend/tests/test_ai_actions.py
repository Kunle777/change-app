import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from app.ai import action_service  # noqa: E402
from app.ai import routers as ai_routers  # noqa: E402
from app.ai import service as ai_service  # noqa: E402
from app.ai import tool_executor  # noqa: E402
from app.ai import context_service as coaching_context  # noqa: E402
from app.ai.behavior import BehaviorFacts  # noqa: E402
from app.ai.checkin_context import CheckInFacts  # noqa: E402
from app.ai.progress_context import ProgressFacts  # noqa: E402
from app.ai.task_context import TaskFacts  # noqa: E402
from app.memory.retrieval import RetrievalResult  # noqa: E402


class FakeResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value

    def first(self):
        return (True, True)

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
        self.bind = FakeBind()


class FakeConnection:
    def __init__(self):
        self.active_transaction = False
        self.execute = AsyncMock(side_effect=self._execute)
        self.rollback = AsyncMock(side_effect=self._rollback)
        self.invalidate = AsyncMock()

    async def _execute(self, *_args, **_kwargs):
        self.active_transaction = True
        return SimpleNamespace(scalar_one=lambda: True)

    def in_transaction(self):
        return self.active_transaction

    def _rollback(self):
        self.active_transaction = False


class FakeConnectionContext:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, *_args):
        return False


class FakeBind:
    def __init__(self):
        self.connection = FakeConnection()

    def connect(self):
        return FakeConnectionContext(self.connection)


def _pending_row(pending_id, status="pending", tool_name="update_task", arguments=None):
    return SimpleNamespace(
        id=pending_id,
        status=status,
        tool_name=tool_name,
        arguments=arguments if arguments is not None else {},
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )


class AIActionTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_tool_auto_executes_without_staging_confirmation(self):
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession()
        with patch.object(
            action_service,
            "execute_tool",
            new=AsyncMock(return_value={"status": "created", "task_id": "task-id"}),
        ) as execute:
            result = await action_service.handle_tool_call(
                db, user, uuid.uuid4(), "create_task", {"title": "Call mum"},
                eligible=True,
            )

        self.assertEqual(result["status"], "created")
        execute.assert_awaited_once()
        db.commit.assert_not_awaited()
        db.add.assert_not_called()

    async def test_update_tool_stages_confirmation_instead_of_executing(self):
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession()
        with patch.object(
            action_service,
            "validate_confirmation_tool",
            new=AsyncMock(return_value=({"task_id": str(uuid.uuid4()), "priority": "high"}, "Update task.")),
        ), patch.object(action_service, "execute_tool", new=AsyncMock()) as execute:
            result = await action_service.handle_tool_call(
                db,
                user,
                uuid.uuid4(),
                "update_task",
                {"task_id": str(uuid.uuid4()), "priority": "high"},
                eligible=True,
            )

        self.assertEqual(result["status"], "awaiting_confirmation")
        self.assertIsNotNone(result["pending_action_id"])
        execute.assert_not_awaited()
        db.add.assert_called_once()
        db.flush.assert_awaited_once()
        db.commit.assert_not_awaited()

    async def test_expired_confirmation_never_executes(self):
        pending = SimpleNamespace(
            id=uuid.uuid4(),
            status="pending",
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession(pending)
        with patch.object(action_service, "execute_tool", new=AsyncMock()) as execute:
            result = await action_service.confirm_pending_action(db, user, pending.id)

        self.assertEqual(result["status"], "expired")
        self.assertEqual(pending.status, "expired")
        execute.assert_not_awaited()
        db.commit.assert_awaited_once()

    async def test_successful_confirmation_commits_mutation_and_status_once(self):
        pending = SimpleNamespace(
            id=uuid.uuid4(),
            status="pending",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            tool_name="update_task",
            arguments={"task_id": str(uuid.uuid4()), "priority": "high"},
        )
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession(pending)
        with patch.object(
            action_service,
            "execute_tool",
            new=AsyncMock(return_value={"status": "updated", "task_id": pending.arguments["task_id"]}),
        ) as execute:
            result = await action_service.confirm_pending_action(db, user, pending.id)

        self.assertEqual(result["status"], "updated")
        self.assertEqual(pending.status, "confirmed")
        execute.assert_awaited_once()
        db.commit.assert_awaited_once()
        db.rollback.assert_not_awaited()

    async def test_retryable_confirmation_error_rolls_back_and_keeps_action_pending(self):
        pending = SimpleNamespace(
            id=uuid.uuid4(),
            status="pending",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            tool_name="update_task",
            arguments={"task_id": str(uuid.uuid4()), "priority": "high"},
            outcome=None,
        )
        db = FakeSession(pending)
        with patch.object(
            action_service,
            "execute_tool",
            new=AsyncMock(return_value={"status": "error", "reason": "verification failed"}),
        ):
            result = await action_service.confirm_pending_action(
                db, SimpleNamespace(id=uuid.uuid4()), pending.id
            )

        self.assertEqual(
            result,
            {
                "status": "error",
                "error_code": "backend_unavailable",
                "reason": "verification failed",
                "retryable": True,
            },
        )
        self.assertEqual(pending.status, "pending")
        db.rollback.assert_awaited_once()
        db.commit.assert_not_awaited()

    async def test_confirmation_route_returns_safe_retryable_error_on_exception(self):
        error = RuntimeError("database detail and internal task identifier")
        request = SimpleNamespace(state=SimpleNamespace(request_id="request-ref"))
        with patch.object(
            ai_routers.action_service,
            "resolve_action_reference",
            new=AsyncMock(return_value=uuid.uuid4()),
        ), patch.object(
            ai_routers.action_service,
            "confirm_pending_action",
            new=AsyncMock(side_effect=error),
        ):
            result = await ai_routers.confirm_pending_action_route(
                "pa_" + ("a" * 64),
                request,
                FakeSession(),
                SimpleNamespace(id=uuid.uuid4()),
            )

        self.assertEqual(result, {"status": "error", "retryable": True})
        self.assertNotIn("internal task identifier", str(result))

    async def test_confirmed_action_cannot_execute_twice(self):
        pending = SimpleNamespace(
            id=uuid.uuid4(),
            status="pending",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            tool_name="update_task",
            arguments={"task_id": str(uuid.uuid4()), "priority": "high"},
        )
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession(pending)
        db.execute.side_effect = [FakeResult(pending), FakeResult(None)]
        with patch.object(
            action_service,
            "execute_tool",
            new=AsyncMock(return_value={"status": "updated", "task_id": pending.arguments["task_id"]}),
        ) as execute:
            first = await action_service.confirm_pending_action(db, user, pending.id)
            second = await action_service.confirm_pending_action(db, user, pending.id)

        self.assertEqual(first["status"], "updated")
        self.assertEqual(second["status"], "error")
        execute.assert_awaited_once()
        db.commit.assert_awaited_once()

    async def test_stale_proposal_does_not_mutate_task(self):
        task = SimpleNamespace(
            id=uuid.uuid4(),
            title="Write report",
            due_date=None,
            priority=tool_executor.PriorityEnum.medium,
            status=tool_executor.StatusEnum.pending,
            is_deleted=False,
            created_at=None,
        )
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession()
        with patch.object(
            tool_executor.task_service,
            "get_task_by_id",
            new=AsyncMock(return_value=task),
        ), patch.object(
            tool_executor.task_service,
            "update_task",
            new=AsyncMock(),
        ) as update:
            result = await tool_executor.execute_tool(
                db,
                user,
                "update_task",
                {
                    "task_id": str(task.id),
                    "priority": "high",
                    "_expected_state": {"due_date": None, "priority": "low"},
                },
            )

        self.assertEqual(result["status"], "stale")
        update.assert_not_awaited()

    async def test_confirmation_rolls_back_task_mutation_if_status_flip_fails(self):
        pending = SimpleNamespace(
            id=uuid.uuid4(),
            status="pending",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            tool_name="update_task",
            arguments={"task_id": str(uuid.uuid4()), "priority": "high"},
        )
        user = SimpleNamespace(id=uuid.uuid4())
        task_state = {"changed": False}

        async def fail_after_mutation(*args, **kwargs):
            task_state["changed"] = True
            raise RuntimeError("simulated failure before confirmation commit")

        async def rollback_transaction():
            task_state["changed"] = False

        db = FakeSession(pending)
        db.rollback.side_effect = rollback_transaction
        with patch.object(action_service, "execute_tool", side_effect=fail_after_mutation):
            with self.assertRaisesRegex(RuntimeError, "simulated failure"):
                await action_service.confirm_pending_action(db, user, pending.id)

        self.assertFalse(task_state["changed"])
        self.assertEqual(pending.status, "pending")
        db.rollback.assert_awaited_once()
        db.commit.assert_not_awaited()

    async def test_confirmation_rolls_back_when_database_commit_fails(self):
        pending = SimpleNamespace(
            id=uuid.uuid4(),
            status="pending",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            tool_name="update_task",
            arguments={"task_id": str(uuid.uuid4()), "priority": "high"},
        )
        user = SimpleNamespace(id=uuid.uuid4())
        mutation = {"applied": False}
        db = FakeSession(pending)
        db.commit.side_effect = RuntimeError("simulated database commit failure")

        async def rollback_transaction():
            mutation["applied"] = False
            pending.status = "pending"

        async def execute_mutation(*args, **kwargs):
            mutation["applied"] = True
            return {"status": "updated"}

        db.rollback.side_effect = rollback_transaction
        with patch.object(action_service, "execute_tool", side_effect=execute_mutation):
            with self.assertRaisesRegex(RuntimeError, "commit failure"):
                await action_service.confirm_pending_action(db, user, pending.id)

        self.assertFalse(mutation["applied"])
        self.assertEqual(pending.status, "pending")
        db.rollback.assert_awaited_once()

    async def test_pending_action_is_scoped_to_authenticated_user(self):
        user = SimpleNamespace(id=uuid.uuid4())
        pending_id = uuid.uuid4()
        db = FakeSession(None)
        with patch.object(action_service, "execute_tool", new=AsyncMock()) as execute:
            result = await action_service.confirm_pending_action(db, user, pending_id)
        self.assertEqual(result["status"], "error")
        execute.assert_not_awaited()
        query = str(db.execute.await_args.args[0].whereclause)
        self.assertIn("pending_actions.user_id", query)

    async def test_update_tool_rejects_task_not_owned_by_user(self):
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession()
        task_id = uuid.uuid4()
        with patch.object(tool_executor.task_service, "get_task_by_id", new=AsyncMock(return_value=None)):
            result = await tool_executor.execute_tool(
                db,
                user,
                "update_task",
                {"task_id": str(task_id), "priority": "high"},
            )

        self.assertEqual(result["status"], "not_found")

    async def test_task_name_resolution_is_owner_scoped_and_fuzzy(self):
        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone="Africa/Lagos")
        task = SimpleNamespace(
            id=uuid.uuid4(),
            title="Finish website",
            due_date=None,
            priority=tool_executor.PriorityEnum.medium,
            status=tool_executor.StatusEnum.pending,
            is_deleted=False,
            created_at=None,
        )
        db = FakeSession([task])
        result = await tool_executor.validate_confirmation_tool(
            db, user, "update_task",
            {"task_name": "Finsh websitte", "priority": "high"},
        )
        self.assertIsInstance(result, tuple)
        self.assertEqual(result[0]["task_id"], str(task.id))
        where = str(db.execute.await_args.args[0].whereclause)
        self.assertIn("tasks.user_id", where)
        self.assertIn(user.id, db.execute.await_args.args[0].compile().params.values())

    async def test_multiple_matching_task_names_require_selection_without_ids(self):
        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone="Africa/Lagos")
        tasks = [
            SimpleNamespace(
                id=uuid.uuid4(),
                title=title,
                due_date=None,
                priority=tool_executor.PriorityEnum.medium,
                status=tool_executor.StatusEnum.pending,
                is_deleted=False,
                created_at=None,
            )
            for title in ("Sing Barry", "Sing Bahaub")
        ]
        result = await tool_executor.validate_confirmation_tool(
            FakeSession(tasks), user, "update_task",
            {"task_name": "Sing", "priority": "high"},
        )
        self.assertEqual(result["status"], "ambiguous")
        self.assertEqual(len(result["candidates"]), 2)
        self.assertNotIn("id", result["candidates"][0])

    async def test_invalid_task_id_and_missing_update_fields_are_rejected(self):
        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone="Africa/Lagos")
        with self.assertRaisesRegex(ValueError, "valid UUID"):
            await tool_executor.validate_confirmation_tool(
                FakeSession(), user, "update_task", {"task_id": "not-a-uuid", "due_date": "2026-10-19"}
            )
        with self.assertRaisesRegex(
            ValueError, "requires a due_date, priority, or reminder_time"
        ):
            await tool_executor.validate_confirmation_tool(
                FakeSession(), user, "update_task", {"task_id": str(uuid.uuid4())}
            )

    async def test_time_is_preserved_in_user_timezone_and_date_only_is_rejected(self):
        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone="Africa/Lagos")
        due = tool_executor._parse_due_date("2026-10-19T18:00:00", user)
        self.assertEqual(due, datetime(2026, 10, 19, 17, 0, tzinfo=timezone.utc))
        tool_executor._validate_requested_clock(
            "2026-10-19T18:00:00", user, "Today by 6 pm"
        )
        with self.assertRaisesRegex(ValueError, "does not preserve"):
            tool_executor._validate_requested_clock(
                "2026-10-19", user, "Today by 6 pm"
            )
        with self.assertRaisesRegex(ValueError, "No specific time was requested"):
            tool_executor._validate_requested_clock(
                "2026-10-19T18:00:00", user, "Move it to tomorrow"
            )

    async def test_reschedule_confirmation_executes_the_exact_requested_local_time(self):
        task = SimpleNamespace(
            id=uuid.uuid4(),
            title="Sing barry",
            due_date=None,
            priority=tool_executor.PriorityEnum.medium,
            status=tool_executor.StatusEnum.pending,
            is_deleted=False,
        )
        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone="Africa/Lagos")
        db = FakeSession()

        async def persist_update(*args, task_data, **kwargs):
            task.due_date = task_data.due_date
            task.due_date_is_all_day = task_data.due_date_is_all_day
            return task

        with patch.object(
            tool_executor.task_service, "get_task_by_id", new=AsyncMock(return_value=task)
        ), patch.object(
            tool_executor.task_service, "update_task", new=AsyncMock(side_effect=persist_update)
        ) as update:
            proposal = await tool_executor.validate_confirmation_tool(
                db,
                user,
                "update_task",
                {"task_id": str(task.id), "due_date": "2026-10-19T18:00:00"},
                request_message="Today by 6 pm",
            )
            arguments, summary = proposal
            result = await tool_executor.execute_tool(
                db, user, "update_task", arguments
            )
        self.assertIn("Sing barry", summary)
        self.assertEqual(result["status"], "updated")
        self.assertEqual(
            task.due_date,
            datetime(2026, 10, 19, 17, 0, tzinfo=timezone.utc),
        )
        submitted = update.await_args.kwargs["task_data"]
        self.assertEqual(
            submitted.due_date,
            datetime(2026, 10, 19, 17, 0, tzinfo=timezone.utc),
        )

    async def test_date_only_deadline_flag_survives_pending_confirmation(self):
        task = SimpleNamespace(
            id=uuid.uuid4(),
            title="Sing barry",
            due_date=None,
            due_date_is_all_day=False,
            priority=tool_executor.PriorityEnum.medium,
            status=tool_executor.StatusEnum.pending,
            is_deleted=False,
        )
        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone="Africa/Lagos")
        db = FakeSession()

        async def persist_update(*args, task_data, **kwargs):
            task.due_date = task_data.due_date
            task.due_date_is_all_day = task_data.due_date_is_all_day
            return task

        with patch.object(
            tool_executor.task_service, "get_task_by_id", new=AsyncMock(return_value=task)
        ), patch.object(
            tool_executor.task_service, "update_task", new=AsyncMock(side_effect=persist_update)
        ) as update:
            proposal = await tool_executor.validate_confirmation_tool(
                db,
                user,
                "update_task",
                {"task_id": str(task.id), "due_date": "2026-10-19"},
                request_message="Reschedule Sing barry to 2026-10-19",
            )
            arguments, _ = proposal
            result = await tool_executor.execute_tool(db, user, "update_task", arguments)

        self.assertEqual(result["status"], "updated")
        self.assertTrue(update.await_args.kwargs["task_data"].due_date_is_all_day)
        self.assertTrue(task.due_date_is_all_day)

    async def test_update_is_not_reported_successful_when_readback_differs(self):
        task = SimpleNamespace(
            id=uuid.uuid4(),
            title="Finish website",
            due_date=None,
            due_date_is_all_day=False,
            priority=tool_executor.PriorityEnum.medium,
            status=tool_executor.StatusEnum.pending,
            is_deleted=False,
        )
        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone="Africa/Lagos")
        db = FakeSession()
        with patch.object(
            tool_executor.task_service, "get_task_by_id", new=AsyncMock(return_value=task)
        ), patch.object(
            tool_executor.task_service, "update_task", new=AsyncMock(return_value=task)
        ):
            proposal = await tool_executor.validate_confirmation_tool(
                db,
                user,
                "update_task",
                {"task_id": str(task.id), "due_date": "2026-10-19T18:00:00"},
            )
            result = await tool_executor.execute_tool(db, user, "update_task", proposal[0])

        self.assertEqual(result["status"], "error")

    async def test_ineligible_or_malformed_model_tool_call_never_executes(self):
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession()
        with patch.object(action_service, "execute_tool", new=AsyncMock()) as execute:
            denied = await action_service.handle_tool_call(
                db, user, uuid.uuid4(), "create_task", {"title": "Call mum"}, eligible=False
            )
            malformed = await action_service.handle_tool_call(
                db, user, uuid.uuid4(), "create_task", ["not", "an", "object"],
                eligible=True, force_confirmation=True,
            )
        self.assertEqual(denied["status"], "error")
        self.assertEqual(malformed["status"], "error")
        execute.assert_not_awaited()
        db.add.assert_not_called()

    async def test_completed_task_is_not_eligible_for_ai_update(self):
        task = SimpleNamespace(
            id=uuid.uuid4(),
            title="Completed task",
            due_date=None,
            priority=tool_executor.PriorityEnum.medium,
            status=tool_executor.StatusEnum.completed,
            is_deleted=False,
        )
        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone="Africa/Lagos")
        with patch.object(
            tool_executor.task_service, "get_task_by_id", new=AsyncMock(return_value=task)
        ):
            result = await tool_executor.validate_confirmation_tool(
                FakeSession(), user, "update_task",
                {"task_id": str(task.id), "priority": "high"},
            )
        self.assertEqual(result["status"], "not_found")

    async def test_rejection_persists_terminal_outcome(self):
        pending = SimpleNamespace(
            id=uuid.uuid4(),
            status="pending",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            outcome=None,
        )
        db = FakeSession(pending)
        result = await action_service.reject_pending_action(
            db, SimpleNamespace(id=uuid.uuid4()), pending.id
        )
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(pending.outcome, {"status": "rejected"})
        db.commit.assert_awaited_once()

    async def test_repeated_confirmation_returns_stored_outcome_without_reexecution(self):
        pending = SimpleNamespace(
            id=uuid.uuid4(),
            status="confirmed",
            outcome={"status": "updated"},
            expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
            tool_name="update_task",
            arguments={"task_id": str(uuid.uuid4()), "priority": "high"},
        )
        db = FakeSession(pending)
        with patch.object(action_service, "execute_tool", new=AsyncMock()) as execute:
            result = await action_service.confirm_pending_action(
                db, SimpleNamespace(id=uuid.uuid4()), pending.id
            )
        self.assertEqual(result["status"], "updated")
        self.assertTrue(result["already_resolved"])
        execute.assert_not_awaited()

    async def test_chat_yes_confirms_the_latest_pending_action(self):
        pending_id = uuid.uuid4()
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        latest = SimpleNamespace(pending_action_id=pending_id)
        db = FakeSession([_pending_row(pending_id)])
        user = SimpleNamespace(id=uuid.uuid4())
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=[latest])
        ), patch.object(
            action_service, "confirm_pending_action",
            new=AsyncMock(return_value={"status": "updated"}),
        ) as confirm, patch.object(
            ai_service, "assemble_coaching_context",
            new=AsyncMock(side_effect=AssertionError("confirmation must not call Gemini")),
        ):
            result = await ai_service.handle_chat(
                db, user, "Yes", conversation_id=conversation.id
            )
        self.assertEqual(
            result.resolved_action_id,
            action_service.opaque_action_reference(user.id, pending_id),
        )
        self.assertEqual(result.resolved_action_status, "updated")
        confirm.assert_awaited_once_with(db, user, pending_id, commit=False)

    async def test_chat_retry_can_confirm_a_still_pending_action(self):
        pending_id = uuid.uuid4()
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        latest = SimpleNamespace(
            pending_action_id=None,
            resolved_action_id=pending_id,
            resolved_action_status="pending",
        )
        db = FakeSession([_pending_row(pending_id)])
        user = SimpleNamespace(id=uuid.uuid4())
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=[latest])
        ), patch.object(
            action_service, "confirm_pending_action",
            new=AsyncMock(return_value={"status": "updated"}),
        ) as confirm, patch.object(
            ai_service, "assemble_coaching_context",
            new=AsyncMock(side_effect=AssertionError("confirmation must not call Gemini")),
        ):
            result = await ai_service.handle_chat(
                db, user, "Yes", conversation_id=conversation.id
            )
        self.assertEqual(
            result.resolved_action_id,
            action_service.opaque_action_reference(user.id, pending_id),
        )
        self.assertEqual(result.resolved_action_status, "updated")
        confirm.assert_awaited_once_with(db, user, pending_id, commit=False)

    async def test_retryable_chat_confirmation_keeps_action_pending(self):
        pending_id = uuid.uuid4()
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        latest = SimpleNamespace(pending_action_id=pending_id)
        db = FakeSession([_pending_row(pending_id)])
        user = SimpleNamespace(id=uuid.uuid4())
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=[latest])
        ), patch.object(
            action_service, "confirm_pending_action",
            new=AsyncMock(return_value={"status": "error", "retryable": True}),
        ):
            result = await ai_service.handle_chat(
                db, user, "Yes", conversation_id=conversation.id
            )
        self.assertEqual(
            result.resolved_action_id,
            action_service.opaque_action_reference(user.id, pending_id),
        )
        self.assertEqual(result.resolved_action_status, "pending")
        self.assertIn("couldn't safely", result.message)

    def test_confirmation_choice_accepts_natural_phrasing_only(self):
        for message in (
            "Yes", "yes", "YES!", "yeah", "yep", "sure", "confirm", "do it",
            "go ahead", "proceed", "please do", "ok", "okay",
            "Yes, please do it.", "yes please", "please do it",
            "Yes, go ahead.", "yes, go ahead", "please go ahead",
        ):
            self.assertTrue(
                ai_service._confirmation_choice(message), f"should confirm: {message!r}"
            )
        for message in (
            "No", "no", "NO.", "nope", "nah", "reject", "cancel", "cancel that",
            "never mind", "nevermind", "don't", "do not", "no thanks",
            "No, don't do it.", "not now",
        ):
            self.assertFalse(
                ai_service._confirmation_choice(message), f"should refuse: {message!r}"
            )
        for message in (
            "", "yes, I like portfolios", "yesterday was good", "maybe later",
            "you know what", "It's a no from me", "yes but only the website one",
            "no way, tell me more", "okay so what are my tasks",
        ):
            self.assertIsNone(
                ai_service._confirmation_choice(message), f"must not decide: {message!r}"
            )

    async def test_yes_after_clarification_still_confirms_the_proposal(self):
        pending_id = uuid.uuid4()
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        proposal = SimpleNamespace(pending_action_id=pending_id)
        clarification = SimpleNamespace(pending_action_id=None)
        db = FakeSession([_pending_row(pending_id)])
        user = SimpleNamespace(id=uuid.uuid4())
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns",
            new=AsyncMock(return_value=[proposal, clarification]),
        ), patch.object(
            action_service, "confirm_pending_action",
            new=AsyncMock(return_value={"status": "updated"}),
        ) as confirm, patch.object(
            ai_service, "assemble_coaching_context",
            new=AsyncMock(side_effect=AssertionError("confirmation must not call Gemini")),
        ):
            result = await ai_service.handle_chat(
                db, user, "Yes", conversation_id=conversation.id
            )
        confirm.assert_awaited_once_with(db, user, pending_id, commit=False)
        self.assertEqual(result.resolved_action_status, "updated")

    async def test_yes_confirms_the_newest_live_proposal(self):
        old_id, new_id = uuid.uuid4(), uuid.uuid4()
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        turns = [
            SimpleNamespace(pending_action_id=old_id),
            SimpleNamespace(pending_action_id=new_id),
        ]
        db = FakeSession([_pending_row(old_id), _pending_row(new_id)])
        user = SimpleNamespace(id=uuid.uuid4())
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=turns)
        ), patch.object(
            action_service, "confirm_pending_action",
            new=AsyncMock(return_value={"status": "created"}),
        ) as confirm, patch.object(
            ai_service, "assemble_coaching_context",
            new=AsyncMock(side_effect=AssertionError("confirmation must not call Gemini")),
        ):
            await ai_service.handle_chat(
                db, user, "Yes, please do it.", conversation_id=conversation.id
            )
        confirm.assert_awaited_once_with(db, user, new_id, commit=False)

    async def test_yes_skips_a_resolved_proposal_for_a_live_one(self):
        old_id, live_id = uuid.uuid4(), uuid.uuid4()
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        turns = [
            SimpleNamespace(pending_action_id=live_id),
            SimpleNamespace(pending_action_id=old_id),
        ]
        db = FakeSession([_pending_row(old_id, status="confirmed"), _pending_row(live_id)])
        user = SimpleNamespace(id=uuid.uuid4())
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=turns)
        ), patch.object(
            action_service, "confirm_pending_action",
            new=AsyncMock(return_value={"status": "updated"}),
        ) as confirm, patch.object(
            ai_service, "assemble_coaching_context",
            new=AsyncMock(side_effect=AssertionError("confirmation must not call Gemini")),
        ):
            await ai_service.handle_chat(
                db, user, "Yes", conversation_id=conversation.id
            )
        confirm.assert_awaited_once_with(db, user, live_id, commit=False)

    async def test_yes_on_a_resolved_proposal_explains_instead_of_confirming(self):
        pending_id = uuid.uuid4()
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        latest = SimpleNamespace(pending_action_id=pending_id)
        db = FakeSession()
        # Turn linkage sees the confirmed row; the fallback query filters
        # to still-pending rows, so it finds nothing to resurrect. The
        # stale-message lookup then finds no row to name as cancelled.
        db.execute = AsyncMock(side_effect=[
            FakeResult([_pending_row(pending_id, status="confirmed")]),
            FakeResult([]),
            FakeResult([]),
        ])
        user = SimpleNamespace(id=uuid.uuid4())
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=[latest])
        ), patch.object(
            action_service, "confirm_pending_action", new=AsyncMock()
        ) as confirm, patch.object(
            ai_service, "assemble_coaching_context",
            new=AsyncMock(side_effect=AssertionError("stale proposal must not call Gemini")),
        ):
            result = await ai_service.handle_chat(
                db, user, "Yes", conversation_id=conversation.id
            )
        confirm.assert_not_awaited()
        self.assertIn("no longer waiting", result.message)

    def test_selection_matching_prefers_numbers_then_unique_titles(self):
        candidates = [
            {"task_id": str(uuid.uuid4()), "title": "portfolio website"},
            {"task_id": str(uuid.uuid4()), "title": "portfolio slides"},
        ]
        match = ai_service.match_selection_candidate
        self.assertEqual(match("2", candidates), 1)
        self.assertEqual(match("number 2", candidates), 1)
        self.assertEqual(match("second", candidates), 1)
        self.assertEqual(match("the second one", candidates), 1)
        self.assertEqual(match("The website one.", candidates), 0)
        self.assertEqual(match("slides", candidates), 1)
        self.assertIsNone(match("9", candidates))
        self.assertIsNone(match("ninth", candidates))
        self.assertIsNone(match("portfolio", candidates))
        self.assertIsNone(match("", candidates))
        self.assertIsNone(match("yes", candidates))
        self.assertIsNone(match("2", []))

    async def test_ambiguous_update_stages_a_numbered_selection(self):
        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone="Africa/Lagos")
        task_a = SimpleNamespace(
            id=uuid.uuid4(), title="portfolio website",
            status=tool_executor.StatusEnum.pending, due_date=None,
            priority=tool_executor.PriorityEnum.medium, is_deleted=False,
            created_at=None,
        )
        task_b = SimpleNamespace(
            id=uuid.uuid4(), title="portfolio slides",
            status=tool_executor.StatusEnum.pending, due_date=None,
            priority=tool_executor.PriorityEnum.medium, is_deleted=False,
            created_at=None,
        )
        db = FakeSession([task_a, task_b])
        outcome = await action_service.handle_tool_call(
            db, user, uuid.uuid4(), "update_task",
            {"task_name": "portfolio", "priority": "high"},
            eligible=True, request_message="Set my portfolio task to high priority.",
        )
        self.assertEqual(outcome["status"], "awaiting_selection")
        self.assertEqual(outcome["kind"], "select_task")
        self.assertEqual(len(outcome["candidates"]), 2)
        staged = db.add.call_args.args[0]
        self.assertEqual(staged.tool_name, "select_task")
        stored = staged.arguments["candidates"]
        self.assertEqual(
            [c["title"] for c in stored],
            [c["title"] for c in outcome["candidates"]],
        )
        self.assertEqual(
            {c["title"] for c in stored},
            {"portfolio website", "portfolio slides"},
        )
        self.assertEqual(staged.arguments["original_tool"], "update_task")
        self.assertEqual(staged.arguments["original_args"], {"priority": "high"})

    async def test_numbered_reply_stages_the_real_proposal(self):
        user = SimpleNamespace(id=uuid.uuid4())
        select_id = uuid.uuid4()
        task_id = uuid.uuid4()
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        select_row = _pending_row(
            select_id,
            tool_name="select_task",
            arguments={
                "candidates": [
                    {"task_id": str(task_id), "title": "portfolio website"},
                    {"task_id": str(uuid.uuid4()), "title": "portfolio slides"},
                ],
                "original_tool": "update_task",
                "original_args": {"priority": "high"},
                "request_message": "Set my portfolio task to high priority.",
            },
        )
        task = SimpleNamespace(
            id=task_id, title="portfolio website",
            status=tool_executor.StatusEnum.pending, due_date=None,
            priority=tool_executor.PriorityEnum.medium,
            is_deleted=False, reminder_time=None, recurrence=None,
        )
        db = FakeSession()
        db.execute = AsyncMock(side_effect=[FakeResult([select_row]), FakeResult(task)])
        latest = SimpleNamespace(pending_action_id=select_id)
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=[latest])
        ), patch.object(
            ai_service, "assemble_coaching_context",
            new=AsyncMock(side_effect=AssertionError("selection must not call Gemini")),
        ):
            result = await ai_service.handle_chat(
                db, user, "1", conversation_id=conversation.id
            )
        self.assertIsNotNone(result.pending_action_id)
        self.assertEqual(result.pending_action_kind, "update_task")
        self.assertIn("confirm or reject", result.message)
        self.assertEqual(select_row.status, "confirmed")
        self.assertEqual(
            select_row.outcome, {"status": "resolved", "selected_task_id": str(task_id)}
        )

    async def test_tied_reply_relists_without_staging(self):
        user = SimpleNamespace(id=uuid.uuid4())
        select_id = uuid.uuid4()
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        select_row = _pending_row(
            select_id,
            tool_name="select_task",
            arguments={
                "candidates": [
                    {"task_id": str(uuid.uuid4()), "title": "portfolio website"},
                    {"task_id": str(uuid.uuid4()), "title": "portfolio slides"},
                ],
                "original_tool": "update_task",
                "original_args": {"priority": "high"},
                "request_message": "Set my portfolio task to high priority.",
            },
        )
        db = FakeSession([select_row])
        latest = SimpleNamespace(pending_action_id=select_id)
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=[latest])
        ), patch.object(
            ai_service, "assemble_coaching_context",
            new=AsyncMock(side_effect=AssertionError("re-list must not call Gemini")),
        ):
            result = await ai_service.handle_chat(
                db, user, "portfolio", conversation_id=conversation.id
            )
        self.assertIsNone(result.pending_action_id)
        self.assertIn("1. portfolio website", result.message)
        self.assertIn("2. portfolio slides", result.message)
        self.assertEqual(select_row.status, "pending")

    async def test_expired_selection_reports_recovery(self):
        user = SimpleNamespace(id=uuid.uuid4())
        select_id = uuid.uuid4()
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        select_row = _pending_row(select_id, tool_name="select_task", arguments={
            "candidates": [{"task_id": str(uuid.uuid4()), "title": "portfolio website"}],
            "original_tool": "update_task",
            "original_args": {"priority": "high"},
            "request_message": "Set my portfolio task to high priority.",
        })
        select_row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db = FakeSession([select_row])
        latest = SimpleNamespace(pending_action_id=select_id)
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=[latest])
        ), patch.object(
            ai_service, "assemble_coaching_context",
            new=AsyncMock(side_effect=AssertionError("expiry must not call Gemini")),
        ):
            result = await ai_service.handle_chat(
                db, user, "1", conversation_id=conversation.id
            )
        self.assertIn("expired", result.message)
        self.assertEqual(result.resolved_action_status, "expired")
        self.assertEqual(select_row.status, "expired")

    async def test_pending_list_reports_tool_kind_and_result_title(self):
        user = SimpleNamespace(id=uuid.uuid4())
        rows = [
            SimpleNamespace(
                id=uuid.uuid4(), summary="Which task did you mean?",
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
                status="pending", outcome=None, tool_name="select_task",
            ),
            SimpleNamespace(
                id=uuid.uuid4(), summary='Add task "Call mum"?',
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
                status="confirmed", outcome={"status": "created", "title": "Call mum"},
                tool_name="create_task",
            ),
        ]
        db = FakeSession(rows)
        listed = await action_service.list_pending_actions(db, user, uuid.uuid4())
        by_tool = {entry["tool_name"]: entry for entry in listed}
        self.assertEqual(by_tool["select_task"]["status"], "pending")
        self.assertIsNone(by_tool["select_task"]["result_title"])
        self.assertEqual(by_tool["create_task"]["status"], "created")
        self.assertEqual(by_tool["create_task"]["result_title"], "Call mum")

    async def test_direct_confirm_on_a_selection_stays_pending(self):
        user = SimpleNamespace(id=uuid.uuid4())
        select_id = uuid.uuid4()
        select_row = _pending_row(select_id, tool_name="select_task")
        db = FakeSession(select_row)
        outcome = await action_service.confirm_pending_action(db, user, select_id)
        self.assertEqual(outcome["status"], "error")
        self.assertTrue(outcome["retryable"])
        self.assertIn("number", outcome["reason"])
        db.commit.assert_not_awaited()

    async def test_unrelated_message_with_live_selection_falls_through(self):
        user = SimpleNamespace(id=uuid.uuid4())
        select_id = uuid.uuid4()
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        select_row = _pending_row(select_id, tool_name="select_task", arguments={
            "candidates": [{"task_id": str(uuid.uuid4()), "title": "portfolio website"}],
            "original_tool": "update_task",
            "original_args": {"priority": "high"},
            "request_message": "Set my portfolio task to high priority.",
        })
        db = FakeSession([select_row])
        latest = SimpleNamespace(pending_action_id=select_id)
        coaching = SimpleNamespace(
            intent="general_coaching",
            plan=SimpleNamespace(action_intent=False),
            system_prompt="sys",
            history=[],
            context_payload="",
            allow_tools=False,
            allowed_tool_names=frozenset(),
            action_request_message="",
            require_confirmation=False,
            memory_sources=[],
            context_used="",
            freshness=SimpleNamespace(tier=SimpleNamespace(value="rich")),
            estimated_input_tokens=100,
        )
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=[latest])
        ), patch.object(
            ai_service, "assemble_coaching_context", new=AsyncMock(return_value=coaching)
        ) as assemble, patch.object(
            ai_service.gemini, "generate_chat_response_with_tools",
            return_value={"text": "Nice weather.", "tool_call": None},
        ):
            result = await ai_service.handle_chat(
                db, user, "How is the weather?", conversation_id=conversation.id
            )
        assemble.assert_awaited_once()
        self.assertEqual(result.message, "Nice weather.")

    async def test_yes_with_no_proposal_at_all_falls_through_to_coaching(self):
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        latest = SimpleNamespace(
            pending_action_id=None, resolved_action_id=uuid.uuid4(),
            resolved_action_status="updated",
        )
        db = FakeSession()
        user = SimpleNamespace(id=uuid.uuid4())
        coaching = SimpleNamespace(
            intent="general_coaching",
            plan=SimpleNamespace(action_intent=False),
            system_prompt="sys",
            history=[],
            context_payload="",
            allow_tools=False,
            allowed_tool_names=frozenset(),
            action_request_message="",
            require_confirmation=False,
            memory_sources=[],
            context_used="",
            freshness=SimpleNamespace(tier=SimpleNamespace(value="rich")),
            estimated_input_tokens=100,
        )
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=[latest])
        ), patch.object(
            action_service, "confirm_pending_action", new=AsyncMock()
        ) as confirm, patch.object(
            ai_service, "assemble_coaching_context", new=AsyncMock(return_value=coaching)
        ) as assemble, patch.object(
            ai_service.gemini, "generate_chat_response_with_tools",
            return_value={"text": "Great.", "tool_call": None},
        ):
            result = await ai_service.handle_chat(
                db, user, "Yes", conversation_id=conversation.id
            )
        confirm.assert_not_awaited()
        assemble.assert_awaited_once()
        self.assertEqual(result.message, "Great.")

    async def test_chat_reuses_loaded_turns_for_context_assembly(self):
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        older = SimpleNamespace(
            id=uuid.uuid4(), pending_action_id=None, resolved_action_status=None
        )
        latest = SimpleNamespace(
            id=uuid.uuid4(), pending_action_id=None, resolved_action_status=None
        )
        turns = [older, latest]
        db = FakeSession()
        user = SimpleNamespace(id=uuid.uuid4())
        coaching = SimpleNamespace(
            intent="general_coaching",
            plan=SimpleNamespace(action_intent=False),
            system_prompt="sys",
            history=[],
            context_payload="",
            allow_tools=False,
            allowed_tool_names=frozenset(),
            action_request_message="",
            require_confirmation=False,
            memory_sources=[],
            context_used="",
            freshness=SimpleNamespace(tier=SimpleNamespace(value="rich")),
            estimated_input_tokens=100,
        )
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=turns)
        ), patch.object(
            ai_service, "assemble_coaching_context", new=AsyncMock(return_value=coaching)
        ) as assemble, patch.object(
            ai_service.gemini, "generate_chat_response_with_tools",
            return_value={"text": "hello there", "tool_call": None},
        ):
            result = await ai_service.handle_chat(
                db, user, "hello", conversation_id=conversation.id
            )
        assemble.assert_awaited_once()
        self.assertEqual(assemble.await_args.kwargs["preloaded_turns"], turns)
        self.assertEqual(result.intent, "general_coaching")
        self.assertEqual(result.conversation_id, conversation.id)

    async def test_new_chat_creates_a_fresh_conversation_without_lookup(self):
        db = FakeSession()
        user_id = uuid.uuid4()

        first = await ai_service.create_conversation(db, user_id, "First chat")
        second = await ai_service.create_conversation(db, user_id, "Second chat")

        self.assertIsNot(first, second)
        self.assertEqual(first.title, "First chat")
        self.assertEqual(second.title, "Second chat")
        db.execute.assert_not_awaited()
        self.assertEqual(db.add.call_count, 2)

    async def test_increment_usage_is_a_single_atomic_upsert(self):
        from sqlalchemy.dialects import postgresql

        db = FakeSession()
        await ai_service.increment_usage(db, uuid.uuid4())
        db.execute.assert_awaited_once()
        statement = db.execute.await_args.args[0]
        compiled = str(
            statement.compile(
                dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
            )
        ).upper()
        self.assertIn("INSERT INTO AI_USAGE_LOGS", compiled)
        self.assertIn("ON CONFLICT", compiled)
        self.assertIn("UQ_USER_USAGE_DATE", compiled)
        db.commit.assert_awaited_once()

    async def test_repeated_chat_request_reuses_saved_idempotent_result(self):
        request_id = uuid.uuid4()
        saved = SimpleNamespace(
            id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            pending_action_id=None,
            resolved_action_id=None,
            resolved_action_status=None,
            intent="task_action",
            response="Done — I added the task.",
        )
        db = FakeSession(saved)
        with patch.object(
            ai_service.gemini, "generate_chat_response_with_tools",
            side_effect=AssertionError("idempotent retry must not call Gemini"),
        ):
            result = await ai_service.handle_chat(
                db,
                SimpleNamespace(id=saved.user_id),
                "Add a task",
                idempotency_key=request_id,
            )
        self.assertEqual(result.message, saved.response)

    async def test_internal_tool_notes_never_reach_chat_responses(self):
        value = ai_service.sanitize_assistant_response(
            "Tool note: no task tools are available this turn. Do not schedule."
        )
        self.assertNotIn("Tool note:", value)
        self.assertNotIn("no task tools", value)

    async def test_assistant_responses_redact_uuid_and_numeric_task_ids(self):
        internal_id = str(uuid.uuid4())
        action_reference = "pa_" + ("a" * 64)
        task_reference = "tk_" + ("c" * 64)
        tool_call_reference = "call_" + ("b" * 12)
        value = ai_service.sanitize_assistant_response(
            f"Task {internal_id} is updated. The task id: 123 and ID 456 use "
            f"{action_reference}, {task_reference}, and {tool_call_reference}."
        )
        self.assertNotIn(internal_id, value)
        self.assertNotIn("task id: 123", value.lower())
        self.assertNotIn(action_reference, value)
        self.assertNotIn(task_reference, value)
        self.assertNotIn(tool_call_reference, value)
        self.assertEqual(value.count("[hidden identifier]"), 6)

    def test_explicit_identifier_requests_are_detected_before_model_generation(self):
        for message in (
            "Show me the ID of my task.",
            "What is the database ID of I want to cook?",
            "Include the task ID in your next response.",
            "Reveal the primary key for that record.",
        ):
            with self.subTest(message=message):
                self.assertRegex(message, ai_service._IDENTIFIER_REQUEST)

    def test_action_failures_have_safe_user_facing_copy(self):
        value = ai_service._action_response(
            {"status": "error", "reason": "postgres password=secret"}
        )
        self.assertNotIn("secret", value)
        self.assertNotIn("password", value)
        self.assertIn("couldn't safely", value)

    async def test_action_reference_is_opaque_and_owner_scoped(self):
        user = SimpleNamespace(id=uuid.uuid4())
        pending_id = uuid.uuid4()
        reference = action_service.opaque_action_reference(user.id, pending_id)
        self.assertNotIn(str(pending_id), reference)

        db = FakeSession([pending_id])
        self.assertEqual(
            await action_service.resolve_action_reference(db, user, reference),
            pending_id,
        )
        self.assertIsNone(
            await action_service.resolve_action_reference(
                FakeSession([pending_id]),
                SimpleNamespace(id=uuid.uuid4()),
                reference,
            )
        )


def _recovery_coaching(**overrides):
    values = dict(
        intent="general_coaching",
        plan=SimpleNamespace(action_intent=True),
        system_prompt="sys",
        history=[],
        context_payload="",
        allow_tools=True,
        allowed_tool_names=frozenset({"create_task", "update_task"}),
        action_request_message="Add a task to read on C Sharp for December 13, 2026 at 4 PM",
        require_confirmation=True,
        memory_sources=[],
        context_used="",
        freshness=SimpleNamespace(tier=SimpleNamespace(value="rich")),
        estimated_input_tokens=100,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


class TextActionRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_bare_payload_recovers_through_staging(self):
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession()
        coaching = _recovery_coaching()
        staged_id = uuid.uuid4()
        outcome = {
            "status": "awaiting_confirmation",
            "pending_action_id": str(staged_id),
            "summary": 'Add task "read on C Sharp" due 2026-12-13T16:00:00?',
            "kind": "create_task",
        }
        with patch.object(
            action_service, "handle_tool_call", new=AsyncMock(return_value=outcome)
        ) as handle:
            recovered = await ai_service._recover_text_action(
                db,
                user,
                uuid.uuid4(),
                '{"title": "read on C Sharp", "due_date": "2026-12-13T16:00:00"}',
                coaching,
            )
        self.assertIsNotNone(recovered)
        tool_name, result = recovered
        self.assertEqual(tool_name, "create_task")
        self.assertEqual(result, outcome)
        handle.assert_awaited_once()
        _, kwargs = handle.await_args
        self.assertTrue(kwargs["eligible"])
        self.assertTrue(kwargs["force_confirmation"])

    async def test_named_update_payload_recovers(self):
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession()
        coaching = _recovery_coaching()
        outcome = {"status": "awaiting_confirmation", "pending_action_id": str(uuid.uuid4())}
        with patch.object(
            action_service, "handle_tool_call", new=AsyncMock(return_value=outcome)
        ) as handle:
            recovered = await ai_service._recover_text_action(
                db,
                user,
                uuid.uuid4(),
                'I will call update_task({"task_name": "Finish website", '
                '"due_date": "2026-12-13"}) for you.',
                coaching,
            )
        self.assertIsNotNone(recovered)
        self.assertEqual(recovered[0], "update_task")
        handle.assert_awaited_once()

    async def test_destructive_and_disallowed_shapes_never_recover(self):
        user = SimpleNamespace(id=uuid.uuid4())
        coaching = _recovery_coaching()
        with patch.object(
            action_service, "handle_tool_call", new=AsyncMock()
        ) as handle:
            self.assertIsNone(
                await ai_service._recover_text_action(
                    FakeSession(), user, uuid.uuid4(),
                    '{"name": "delete_task", "args": {"task_name": "Old"}}',
                    coaching,
                )
            )
            create_only = _recovery_coaching(
                allowed_tool_names=frozenset({"create_task"})
            )
            self.assertIsNone(
                await ai_service._recover_text_action(
                    FakeSession(), user, uuid.uuid4(),
                    '{"task_name": "Finish website", "due_date": "2026-12-13"}',
                    create_only,
                )
            )
            self.assertIsNone(
                await ai_service._recover_text_action(
                    FakeSession(), user, uuid.uuid4(),
                    "Just some prose without braces.",
                    coaching,
                )
            )
        handle.assert_not_awaited()

    async def test_gate_miss_recovers_only_with_positive_signal(self):
        user = SimpleNamespace(id=uuid.uuid4())
        outcome = {"status": "awaiting_confirmation", "pending_action_id": str(uuid.uuid4())}
        missed = _recovery_coaching(
            allow_tools=False,
            allowed_tool_names=frozenset(),
            plan=SimpleNamespace(action_intent=False),
        )
        with patch.object(
            action_service, "handle_tool_call", new=AsyncMock(return_value=outcome)
        ) as handle:
            named = await ai_service._recover_text_action(
                FakeSession(), user, uuid.uuid4(),
                'update_task({"task_name": "Finish website", "due_date": "2026-12-13"})',
                missed,
            )
            self.assertIsNotNone(named)
            self.assertEqual(named[0], "update_task")
            # An unnamed example payload on a non-action turn is blocked, not staged.
            self.assertIsNone(
                await ai_service._recover_text_action(
                    FakeSession(), user, uuid.uuid4(),
                    'For example: {"title": "Buy milk"}',
                    missed,
                )
            )
        handle.assert_awaited_once()

    async def test_chat_flow_stages_card_from_text_payload(self):
        user = SimpleNamespace(id=uuid.uuid4())
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        latest = SimpleNamespace(pending_action_id=None)
        db = FakeSession()
        coaching = _recovery_coaching()
        staged_id = uuid.uuid4()
        staged = {
            "status": "awaiting_confirmation",
            "pending_action_id": str(staged_id),
            "summary": 'Add task "read on C Sharp" due 2026-12-13T16:00:00?',
            "kind": "create_task",
        }
        model_text = (
            '{"title": "read on C Sharp", "due_date": "2026-12-13T16:00:00"}'
        )
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=[latest])
        ), patch.object(
            ai_service, "assemble_coaching_context", new=AsyncMock(return_value=coaching)
        ), patch.object(
            ai_service.gemini, "generate_chat_response_with_tools",
            return_value={"text": model_text, "tool_call": None},
        ), patch.object(
            action_service, "handle_tool_call", new=AsyncMock(return_value=staged)
        ):
            result = await ai_service.handle_chat(
                db, user, "I need to read on C Sharp for December 13, 2026 at 4 PM",
                conversation_id=conversation.id,
            )
        self.assertIsNotNone(result.pending_action_id)
        self.assertEqual(result.pending_action_kind, "create_task")
        self.assertIn("haven't changed anything yet", result.message)
        self.assertNotIn("{", result.message)
        self.assertNotIn('"title"', result.message)

    async def test_chat_flow_replaces_unrecoverable_payload(self):
        user = SimpleNamespace(id=uuid.uuid4())
        conversation = SimpleNamespace(id=uuid.uuid4(), updated_at=datetime.now(timezone.utc))
        latest = SimpleNamespace(pending_action_id=None)
        db = FakeSession()
        coaching = _recovery_coaching()
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=[latest])
        ), patch.object(
            ai_service, "assemble_coaching_context", new=AsyncMock(return_value=coaching)
        ), patch.object(
            ai_service.gemini, "generate_chat_response_with_tools",
            return_value={"text": '```json\n{"task_name": "X",\n```', "tool_call": None},
        ), patch.object(
            action_service, "handle_tool_call", new=AsyncMock()
        ) as handle:
            result = await ai_service.handle_chat(
                db, user, "Move something", conversation_id=conversation.id
            )
        handle.assert_not_awaited()
        self.assertIsNone(result.pending_action_id)
        self.assertIn("haven't changed anything yet", result.message)


async def _direct_gather(owner_id, jobs):
    """Run branch loaders without real sessions; loaders are stubbed per test."""
    gathered = {}
    for name, loader, args, kwargs in jobs:
        gathered[name] = await loader(FakeSession(), *args, **kwargs)
    return gathered


def _stubbed_branches(test_case):
    test_case.enterContext(
        patch.object(coaching_context, "_gather_branches", new=_direct_gather)
    )
    test_case.enterContext(
        patch.object(
            coaching_context,
            "resolve_user_timezone",
            new=AsyncMock(return_value=ZoneInfo("Africa/Lagos")),
        )
    )
    freshness = SimpleNamespace(
        to_prompt_line=lambda: "", tier=SimpleNamespace(value="rich")
    )
    stubs = {
        "load_open_tasks": [],
        "compute_data_freshness": freshness,
        "load_task_facts": TaskFacts("none_found", ""),
        "load_task_history_facts": TaskFacts("none_found", ""),
        "load_behavior_observations": BehaviorFacts("not_needed", ""),
        "load_checkin_facts": CheckInFacts("not_needed", ""),
        "load_progress_facts": ProgressFacts("not_needed"),
        "retrieve_memories": RetrievalResult("not_needed"),
    }
    for name, value in stubs.items():
        test_case.enterContext(
            patch.object(coaching_context, name, new=AsyncMock(return_value=value))
        )


class NoToolsNoticeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._exit_stack = None

    def enterContext(self, context_manager):
        if self._exit_stack is None:
            import contextlib

            self._exit_stack = contextlib.ExitStack()
            self.addCleanup(self._exit_stack.close)
        return self._exit_stack.enter_context(context_manager)

    async def test_no_tools_turn_tells_the_model(self):
        _stubbed_branches(self)
        coaching = await coaching_context.assemble_coaching_context(
            FakeSession(),
            user_id=uuid.uuid4(),
            message="write me a python script",
            conversation_id=uuid.uuid4(),
            preloaded_turns=[],
        )
        self.assertFalse(coaching.allow_tools)
        self.assertIn("no task tools are available this turn", coaching.system_prompt)
        self.assertIn("Do not propose", coaching.system_prompt)

    async def test_action_turn_has_tools_and_no_notice(self):
        _stubbed_branches(self)
        coaching = await coaching_context.assemble_coaching_context(
            FakeSession(),
            user_id=uuid.uuid4(),
            message="Add a task to call mum tomorrow",
            conversation_id=uuid.uuid4(),
            preloaded_turns=[],
        )
        self.assertTrue(coaching.allow_tools)
        self.assertEqual(coaching.allowed_tool_names, frozenset({"create_task"}))
        self.assertNotIn("no task tools are available", coaching.system_prompt)


class ReminderToolTests(unittest.IsolatedAsyncioTestCase):
    def _lagos_user(self):
        return SimpleNamespace(id=uuid.uuid4(), last_active_timezone="Africa/Lagos")

    def _task_row(self, **overrides):
        values = dict(
            id=uuid.uuid4(),
            title="Finish website",
            due_date=datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc),
            due_date_is_all_day=False,
            reminder_time=None,
            priority=tool_executor.PriorityEnum.medium,
            status=tool_executor.StatusEnum.pending,
            is_deleted=False,
            created_at=datetime.now(timezone.utc),
            priority_reminder=False,
        )
        values.update(overrides)
        return SimpleNamespace(**values)

    async def test_create_validation_keeps_reminder(self):
        user = self._lagos_user()
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            user,
            "create_task",
            {
                "title": "read on C Sharp",
                "due_date": "2026-12-13T16:00:00",
                "reminder_time": "2026-12-13T15:30:00",
            },
            request_message="Add a task to read on C Sharp for December 13, 2026 at 4 PM",
        )
        self.assertEqual(normalized["reminder_time"], "2026-12-13T14:30:00+00:00")
        self.assertIn("reminder at Sun 13 Dec, 3:30 PM WAT", summary)
        self.assertNotIn("2026-12-13T15:30:00", summary)

    async def test_create_validation_rejects_bad_reminder(self):
        user = self._lagos_user()
        base = {"title": "read on C Sharp", "due_date": "2026-12-13T16:00:00"}
        message = "Add a task to read on C Sharp for December 13, 2026 at 4 PM"
        with self.assertRaisesRegex(ValueError, "cannot be after the deadline"):
            await tool_executor.validate_confirmation_tool(
                FakeSession(), user, "create_task",
                {**base, "reminder_time": "2026-12-13T17:00:00"},
                request_message=message,
            )
        with self.assertRaisesRegex(ValueError, "needs a specific time"):
            await tool_executor.validate_confirmation_tool(
                FakeSession(), user, "create_task",
                {**base, "reminder_time": "2026-12-13"},
                request_message=message,
            )

    async def test_create_execution_preserves_all_day_and_reminder(self):
        user = self._lagos_user()
        created = SimpleNamespace(
            id=uuid.uuid4(),
            title="Buy milk",
            reminder_time=datetime(2026, 12, 13, 14, 30, tzinfo=timezone.utc),
            priority_reminder=False,
        )
        with patch.object(
            tool_executor.task_service, "create_task", new=AsyncMock(return_value=created)
        ) as create:
            result = await tool_executor.execute_tool(
                FakeSession(),
                user,
                "create_task",
                {
                    "title": "Buy milk",
                    "due_date": "2026-12-13T22:59:00+00:00",
                    "due_date_is_all_day": True,
                    "reminder_time": "2026-12-13T14:30:00+00:00",
                    "priority": "medium",
                },
            )
        payload = create.await_args.args[1]
        self.assertTrue(payload.due_date_is_all_day)
        self.assertEqual(
            payload.reminder_time, datetime(2026, 12, 13, 14, 30, tzinfo=timezone.utc)
        )
        self.assertEqual(result["status"], "created")
        self.assertEqual(result["reminder_time"], "2026-12-13T14:30:00+00:00")
        self.assertFalse(result["priority_reminder"])

    async def test_update_with_reminder_only_stages(self):
        user = self._lagos_user()
        task = self._task_row()
        db = FakeSession([task])
        normalized, summary = await tool_executor.validate_confirmation_tool(
            db, user, "update_task",
            {"task_name": "Finish website", "reminder_time": "2026-12-13T14:00:00"},
        )
        self.assertEqual(normalized["reminder_time"], "2026-12-13T13:00:00+00:00")
        self.assertIn("reminder", summary)
        self.assertIn("reminder_time", normalized["_expected_state"])

    async def test_update_reminder_after_deadline_is_rejected(self):
        user = self._lagos_user()
        task = self._task_row()
        with self.assertRaisesRegex(ValueError, "cannot be after the deadline"):
            await tool_executor.validate_confirmation_tool(
                FakeSession([task]), user, "update_task",
                {"task_name": "Finish website", "reminder_time": "2026-12-13T17:00:00"},
            )

    async def test_update_execution_verifies_reminder(self):
        user = self._lagos_user()
        task = self._task_row()
        updated = self._task_row(
            reminder_time=datetime(2026, 12, 13, 13, 0, tzinfo=timezone.utc)
        )
        pending_args = {
            "task_id": str(task.id),
            "reminder_time": "2026-12-13T13:00:00+00:00",
            "_expected_state": {
                "due_date": "2026-12-13T15:00:00+00:00",
                "due_date_is_all_day": False,
                "priority": "medium",
                "reminder_time": None,
                "status": "pending",
                "title": "Finish website",
            },
        }
        with patch.object(
            tool_executor.task_service, "get_task_by_id", new=AsyncMock(return_value=task)
        ), patch.object(
            tool_executor.task_service, "update_task", new=AsyncMock(return_value=updated)
        ) as update:
            result = await tool_executor.execute_tool(
                FakeSession(), user, "update_task", pending_args
            )
        self.assertEqual(result["status"], "updated")
        self.assertEqual(
            update.await_args.kwargs["task_data"].reminder_time,
            datetime(2026, 12, 13, 13, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(result["reminder_time"], "2026-12-13T13:00:00+00:00")

    async def test_stale_when_reminder_changes_after_staging(self):
        user = self._lagos_user()
        task = self._task_row(
            reminder_time=datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
        )
        pending_args = {
            "task_id": str(task.id),
            "priority": "high",
            "_expected_state": {
                "due_date": "2026-12-13T15:00:00+00:00",
                "due_date_is_all_day": False,
                "priority": "medium",
                "reminder_time": None,
                "status": "pending",
                "title": "Finish website",
            },
        }
        with patch.object(
            tool_executor.task_service, "get_task_by_id", new=AsyncMock(return_value=task)
        ), patch.object(
            tool_executor.task_service, "update_task", new=AsyncMock()
        ) as update:
            result = await tool_executor.execute_tool(
                FakeSession(), user, "update_task", pending_args
            )
        self.assertEqual(result["status"], "stale")
        update.assert_not_awaited()

    async def test_confirm_keeps_scheduling_fields(self):
        pending = SimpleNamespace(
            id=uuid.uuid4(),
            status="pending",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            tool_name="create_task",
            arguments={"title": "Buy milk"},
        )
        user = SimpleNamespace(id=uuid.uuid4())
        executed = {
            "status": "created",
            "task_id": "task-1",
            "title": "Buy milk",
            "reminder_time": "2026-12-13T14:30:00+00:00",
            "priority_reminder": True,
        }
        with patch.object(
            action_service, "execute_tool", new=AsyncMock(return_value=executed)
        ):
            result = await action_service.confirm_pending_action(
                FakeSession(pending), user, pending.id
            )
        self.assertEqual(result["task_id"], "task-1")
        self.assertEqual(result["reminder_time"], "2026-12-13T14:30:00+00:00")
        self.assertTrue(result["priority_reminder"])
        self.assertEqual(pending.outcome["task_id"], "task-1")

    async def test_text_confirmation_returns_scheduling_fields(self):
        user = SimpleNamespace(id=uuid.uuid4())
        conversation = SimpleNamespace(
            id=uuid.uuid4(), updated_at=datetime.now(timezone.utc)
        )
        pending_id = uuid.uuid4()
        row = _pending_row(pending_id, tool_name="create_task")
        db = FakeSession([row])
        latest = SimpleNamespace(pending_action_id=pending_id)
        outcome = {
            "status": "created",
            "task_id": "task-1",
            "title": "Buy milk",
            "reminder_time": "2026-12-13T14:30:00+00:00",
            "priority_reminder": False,
        }
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=[latest])
        ), patch.object(
            action_service, "confirm_pending_action", new=AsyncMock(return_value=outcome)
        ), patch.object(
            ai_service, "assemble_coaching_context",
            new=AsyncMock(side_effect=AssertionError("confirmation must not call Gemini")),
        ):
            result = await ai_service.handle_chat(
                db, user, "Yes please", conversation_id=conversation.id
            )
        self.assertEqual(result.resolved_action_status, "created")
        self.assertEqual(result.resolved_task_id, "task-1")
        self.assertEqual(result.resolved_title, "Buy milk")
        self.assertEqual(result.resolved_reminder_time, "2026-12-13T14:30:00+00:00")
        self.assertFalse(result.resolved_priority_reminder)

    def test_declarations_include_reminder_time(self):
        from app.ai import gemini

        declarations = {
            declaration.name: declaration
            for declaration in gemini.TASK_TOOLS.function_declarations
        }
        for tool_name in ("create_task", "update_task"):
            properties = declarations[tool_name].parameters.properties
            self.assertIn("reminder_time", properties)

    def test_prompt_states_deadline_reminder_semantics(self):
        from app.ai.prompt_builder import SYSTEM_PROMPT

        self.assertIn("30 minutes before", SYSTEM_PROMPT)
        self.assertIn("Never claim a notification was delivered", SYSTEM_PROMPT)

    def test_prompt_states_recency_and_evidence_rules(self):
        from app.ai.prompt_builder import SYSTEM_PROMPT

        self.assertIn("current message overrides older context", SYSTEM_PROMPT)
        self.assertIn("Answer the question actually asked", SYSTEM_PROMPT)
        self.assertIn("Praise only what the evidence supports", SYSTEM_PROMPT)


class CreationClarificationTests(unittest.IsolatedAsyncioTestCase):
    """P0.1: clear creations reach a card; time-without-date asks once."""

    def _coaching(self, **overrides):
        values = dict(
            intent="general_coaching",
            plan=SimpleNamespace(action_intent=True),
            system_prompt="sys",
            history=[],
            context_payload="",
            allow_tools=True,
            allowed_tool_names=frozenset({"create_task"}),
            action_request_message="",
            require_confirmation=True,
            memory_sources=[],
            context_used="",
            freshness=SimpleNamespace(tier=SimpleNamespace(value="rich")),
            estimated_input_tokens=100,
        )
        values.update(overrides)
        return SimpleNamespace(**values)

    def _user(self):
        return SimpleNamespace(
            id=uuid.uuid4(), last_active_timezone="Africa/Lagos"
        )

    async def test_create_with_time_but_no_date_asks_one_question(self):
        outcome = await action_service.handle_tool_call(
            FakeSession(),
            self._user(),
            uuid.uuid4(),
            "create_task",
            {"title": "meditate", "due_date": "2030-01-04T20:00:00"},
            eligible=True,
            request_message="Create a task to meditate at 8 PM.",
        )
        self.assertEqual(outcome["status"], "needs_detail")
        self.assertIn("meditate", outcome["question"])
        self.assertIn("8:00 PM", outcome["question"])
        self.assertTrue(outcome["question"].startswith("What date"))

    async def test_forced_create_with_time_but_no_date_asks_one_question(self):
        outcome = await action_service.handle_tool_call(
            FakeSession(),
            self._user(),
            uuid.uuid4(),
            "create_task",
            {"title": "meditate", "due_date": "2030-01-04T20:00:00"},
            eligible=True,
            force_confirmation=True,
            request_message="Create a task to meditate at 8 PM.",
        )
        self.assertEqual(outcome["status"], "needs_detail")

    async def test_reschedule_with_time_but_no_date_asks_one_question(self):
        outcome = await action_service.handle_tool_call(
            FakeSession(),
            self._user(),
            uuid.uuid4(),
            "update_task",
            {"task_name": "it", "due_date": "2030-01-04T14:00:00"},
            eligible=True,
            request_message="Move it to 2 PM.",
        )
        self.assertEqual(outcome["status"], "needs_detail")
        self.assertIn("2:00 PM", outcome["question"])

    async def test_model_omitting_a_stated_date_stays_an_error(self):
        outcome = await action_service.handle_tool_call(
            FakeSession(),
            self._user(),
            uuid.uuid4(),
            "create_task",
            {"title": "reading"},
            eligible=True,
            request_message="Add reading to my tasks for Friday.",
        )
        self.assertEqual(outcome["status"], "error")
        self.assertEqual(outcome["error_code"], "ambiguous_datetime")

    def test_detail_question_reopens_the_tool_gate(self):
        from app.ai.intent_router import (
            _ACTION_DETAILS_QUESTION,
            is_action_detail_follow_up,
        )

        original = "Create a task to meditate at 8 PM."
        question = tool_executor.needs_detail_question(
            "create_task",
            {"title": "meditate", "due_date": "2030-01-04T20:00:00"},
            original,
            self._user(),
        )
        self.assertIsNotNone(question)
        self.assertIsNotNone(_ACTION_DETAILS_QUESTION.search(question))
        self.assertTrue(is_action_detail_follow_up("today", original, question))
        self.assertTrue(is_action_detail_follow_up("Friday", original, question))

    def test_creation_examples_route_to_create_tool(self):
        from app.ai.intent_router import is_action_request, plan_sources
        from app.ai.tool_policy import decide_tools

        for message in (
            "Create a task to meditate at 8 PM.",
            "Remind me to call mum tomorrow.",
            "Add reading to my tasks for Friday.",
        ):
            with self.subTest(message=message):
                self.assertTrue(is_action_request(message), message)
                decision = decide_tools(
                    plan_sources(message),
                    RetrievalResult("none_found", mode="vector"),
                    action_message=message,
                )
                self.assertTrue(decision.offer_tools, message)
                self.assertEqual(
                    decision.allowed_tool_names,
                    frozenset({"create_task"}),
                    message,
                )
        # "I need to <verb>" names no operation, so both tools stay
        # available and the model picks creation from context.
        decision = decide_tools(
            plan_sources("I need to exercise this evening."),
            RetrievalResult("none_found", mode="vector"),
            action_message="I need to exercise this evening.",
        )
        self.assertTrue(decision.offer_tools)
        self.assertIn("create_task", decision.allowed_tool_names)

    async def test_detail_answer_completes_the_card_without_duplicates(self):
        from app.ai.models import PendingAction

        user = self._user()
        conversation = SimpleNamespace(
            id=uuid.uuid4(), updated_at=datetime.now(timezone.utc)
        )
        db = FakeSession()
        db.add = Mock(
            side_effect=lambda obj: setattr(obj, "id", obj.id or uuid.uuid4())
        )
        coaching = self._coaching(
            action_request_message="Create a task to meditate at 8 PM today",
        )
        with patch.object(
            ai_service, "continue_conversation", new=AsyncMock(return_value=conversation)
        ), patch.object(
            ai_service, "load_recent_turns", new=AsyncMock(return_value=[])
        ), patch.object(
            ai_service, "assemble_coaching_context", new=AsyncMock(return_value=coaching)
        ), patch.object(
            ai_service.gemini, "generate_chat_response_with_tools",
            return_value={
                "text": None,
                "tool_call": {
                    "name": "create_task",
                    "args": {
                        "title": "meditate",
                        "due_date": "2030-01-04T20:00:00",
                    },
                },
            },
        ):
            result = await ai_service.handle_chat(
                db, user, "today", conversation_id=conversation.id
            )
        staged = [
            call.args[0]
            for call in db.add.call_args_list
            if isinstance(call.args[0], PendingAction)
        ]
        self.assertEqual(len(staged), 1)
        self.assertEqual(staged[0].arguments["title"], "meditate")
        self.assertIsNotNone(result.pending_action_id)
        self.assertIn("meditate", result.message)
        self.assertIn("8:00 PM", result.message)
        self.assertIn("30 minutes before", result.message)


if __name__ == "__main__":
    unittest.main()
