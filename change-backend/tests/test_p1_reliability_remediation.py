"""Remaining reliability remediation: action separation, idempotency, dates,
coaching accuracy, error transparency, voice, and security review.

Companion to test_p0_chat_reliability.py (pending-first replies, honesty
guards, bedtime scheduling). Each class below maps to a section of the
remediation brief; every fix here carries at least one regression test.
"""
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
from app.ai.freshness_service import apply_request_timezone  # noqa: E402
from app.ai.task_context import _is_overdue  # noqa: E402
from app.ai.tool_policy import _tools_for_action  # noqa: E402
from app.tasks import routers as task_routers  # noqa: E402
from app.tasks import service as task_service  # noqa: E402
from app.tasks.models import PriorityEnum, StatusEnum  # noqa: E402
from app.tasks.schemas import TaskCreate, TaskUpdate  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402


class FakeResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value

    def scalar_one(self):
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
        "title": "portfolio review",
        "status": StatusEnum.pending,
        "priority": PriorityEnum.medium,
        "is_deleted": False,
        "due_date": datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc),
        "due_date_is_all_day": False,
        "reminder_time": None,
        "completed_at": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class ActionSeparationTests(unittest.IsolatedAsyncioTestCase):
    """Remediation §2D: the four task tools stay distinct with their policy."""

    def test_only_create_may_auto_execute(self):
        self.assertEqual(tool_executor.AUTO_EXECUTE_TOOLS, {"create_task"})
        self.assertEqual(
            tool_executor.CONFIRMATION_REQUIRED_TOOLS,
            {"update_task", "delete_task", "complete_task"},
        )

    def test_tool_routing_keeps_completion_distinct(self):
        self.assertEqual(
            _tools_for_action("I finished the report"), frozenset({"complete_task"})
        )
        self.assertEqual(
            _tools_for_action("mark the report as done"), frozenset({"complete_task"})
        )
        self.assertEqual(
            _tools_for_action("I've completed the report"), frozenset({"complete_task"})
        )
        self.assertEqual(
            _tools_for_action("I'm done with the report"), frozenset({"complete_task"})
        )
        self.assertEqual(_tools_for_action("cancel the report"), frozenset({"delete_task"}))
        self.assertEqual(
            _tools_for_action("move the report to Friday"), frozenset({"update_task"})
        )
        self.assertEqual(
            _tools_for_action("add a task to call mum"), frozenset({"create_task"})
        )

    def test_unknown_tool_names_are_rejected(self):
        for name in ("select_task", "list_tasks", "create", ""):
            with self.subTest(name=name):
                self.assertNotIn(name, tool_executor.SUPPORTED_TOOLS)

    async def test_complete_task_always_stages_for_confirmation(self):
        validated = ({"task_id": str(uuid.uuid4())}, 'Mark "X" as completed?')
        with (
            patch.object(
                action_service, "validate_confirmation_tool", AsyncMock(return_value=validated)
            ),
            patch.object(
                action_service,
                "stage_pending_action",
                AsyncMock(
                    return_value=SimpleNamespace(
                        id=uuid.uuid4(), summary=validated[1]
                    )
                ),
            ) as stage,
        ):
            outcome = await action_service.handle_tool_call(
                FakeSession(),
                _user(),
                uuid.uuid4(),
                "complete_task",
                {"task_name": "X"},
                eligible=True,
                force_confirmation=False,
            )
        self.assertEqual(outcome["status"], "awaiting_confirmation")
        self.assertEqual(outcome["kind"], "complete_task")
        stage.assert_awaited_once()

    async def test_ineligible_tool_call_is_rejected(self):
        outcome = await action_service.handle_tool_call(
            FakeSession(),
            _user(),
            uuid.uuid4(),
            "delete_task",
            {"task_name": "X"},
            eligible=False,
        )
        self.assertEqual(outcome["status"], "error")
        self.assertIn("not available", outcome["reason"])

    async def test_completion_hedges_never_route_to_complete(self):
        # "Almost done" is progress talk, not completion: it must not reach
        # the completion tool even when the turn carries action intent.
        self.assertEqual(
            _tools_for_action("I am almost done with the report"),
            frozenset({"create_task", "update_task"}),
        )


class ActionFingerprintTests(unittest.TestCase):
    """Remediation §3A: stable identity for a staged logical action."""

    def test_same_action_has_stable_fingerprint(self):
        args = {
            "title": "Call mum",
            "due_date": "2026-12-13T15:00:00+00:00",
            "due_date_is_all_day": False,
            "priority": "medium",
        }
        self.assertEqual(
            action_service._action_fingerprint("create_task", dict(args)),
            action_service._action_fingerprint("create_task", dict(args)),
        )

    def test_title_normalization_dedupes(self):
        base = {"title": "Call mum", "priority": "medium"}
        noisy = {"title": "  CALL   mum ", "priority": "medium"}
        self.assertEqual(
            action_service._action_fingerprint("create_task", base),
            action_service._action_fingerprint("create_task", noisy),
        )

    def test_distinct_details_have_distinct_fingerprints(self):
        base = {"title": "Call mum", "priority": "medium"}
        for variant in (
            {"title": "Call dad", "priority": "medium"},
            {"title": "Call mum", "priority": "high"},
            {"title": "Call mum", "priority": "medium", "due_date": "2026-12-13"},
        ):
            with self.subTest(variant=variant):
                self.assertNotEqual(
                    action_service._action_fingerprint("create_task", base),
                    action_service._action_fingerprint("create_task", variant),
                )

    def test_expected_state_is_excluded(self):
        base = {"task_id": str(uuid.uuid4()), "priority": "HIGH"}
        with_snapshot = dict(base, _expected_state={"title": "X"})
        self.assertEqual(
            action_service._action_fingerprint("update_task", base),
            action_service._action_fingerprint("update_task", with_snapshot),
        )

    def test_selection_and_unknown_tools_have_no_fingerprint(self):
        self.assertIsNone(action_service._action_fingerprint("select_task", {}))
        self.assertIsNone(action_service._action_fingerprint("list_tasks", {}))
        self.assertIsNone(action_service._action_fingerprint("create_task", {}))


class DuplicateStagingTests(unittest.IsolatedAsyncioTestCase):
    """Remediation §3A: a repeated identical submission reuses its proposal."""

    def _validated(self):
        return (
            {"title": "Call mum", "priority": "medium"},
            'Add task "Call mum"?',
        )

    async def test_repeat_reuses_open_proposal(self):
        existing = SimpleNamespace(
            id=uuid.uuid4(), summary='Add task "Call mum"?'
        )
        db = FakeSession(result=existing)
        with (
            patch.object(
                action_service,
                "validate_confirmation_tool",
                AsyncMock(return_value=self._validated()),
            ),
            patch.object(
                action_service, "stage_pending_action", AsyncMock()
            ) as stage,
        ):
            outcome = await action_service.handle_tool_call(
                db,
                _user(),
                uuid.uuid4(),
                "create_task",
                {"title": "call  mum"},
                eligible=True,
                force_confirmation=True,
            )
        self.assertEqual(outcome["status"], "awaiting_confirmation")
        self.assertEqual(outcome["pending_action_id"], str(existing.id))
        self.assertEqual(outcome["summary"], existing.summary)
        stage.assert_not_awaited()

    async def test_first_submission_stages_with_fingerprint(self):
        db = FakeSession(result=None)
        with patch.object(
            action_service,
            "validate_confirmation_tool",
            AsyncMock(return_value=self._validated()),
        ):
            outcome = await action_service.handle_tool_call(
                db,
                _user(),
                uuid.uuid4(),
                "create_task",
                {"title": "Call mum"},
                eligible=True,
                force_confirmation=True,
            )
        self.assertEqual(outcome["status"], "awaiting_confirmation")
        staged = db.add.call_args.args[0]
        self.assertEqual(staged.tool_name, "create_task")
        self.assertIsNotNone(staged.action_fingerprint)
        self.assertEqual(len(staged.action_fingerprint), 64)

    async def test_concurrent_staging_loser_reuses_winner(self):
        from sqlalchemy.exc import IntegrityError

        existing = SimpleNamespace(
            id=uuid.uuid4(), summary='Add task "Call mum"?'
        )
        db = FakeSession(result=existing)
        with (
            patch.object(
                action_service,
                "validate_confirmation_tool",
                AsyncMock(return_value=self._validated()),
            ),
            patch.object(
                action_service,
                "stage_pending_action",
                AsyncMock(
                    side_effect=IntegrityError(
                        "INSERT INTO pending_actions",
                        {},
                        Exception("duplicate key"),
                    )
                ),
            ),
        ):
            # Pre-check runs first and finds nothing (winner not yet
            # visible), then the insert collides: script the two reads.
            db.execute = AsyncMock(
                side_effect=[FakeResult(None), FakeResult(existing)]
            )
            outcome = await action_service.handle_tool_call(
                db,
                _user(),
                uuid.uuid4(),
                "create_task",
                {"title": "Call mum"},
                eligible=True,
                force_confirmation=True,
            )
        self.assertEqual(outcome["status"], "awaiting_confirmation")
        self.assertEqual(outcome["pending_action_id"], str(existing.id))
        db.rollback.assert_awaited_once()

    async def test_unrelated_integrity_error_still_raises(self):
        db = FakeSession(result=None)
        with (
            patch.object(
                action_service,
                "validate_confirmation_tool",
                AsyncMock(return_value=self._validated()),
            ),
            patch.object(
                action_service,
                "stage_pending_action",
                AsyncMock(
                    side_effect=IntegrityError(
                        "INSERT INTO pending_actions",
                        {},
                        Exception("duplicate key"),
                    )
                ),
            ),
        ):
            with self.assertRaises(IntegrityError):
                await action_service.handle_tool_call(
                    db,
                    _user(),
                    uuid.uuid4(),
                    "create_task",
                    {"title": "Call mum"},
                    eligible=True,
                    force_confirmation=True,
                )


class DirectTaskIdempotencyTests(unittest.IsolatedAsyncioTestCase):
    """Remediation §3B: POST /api/tasks retries never create a second task."""

    def _payload(self):
        return TaskCreate(title="Call mum")

    async def test_first_submission_creates_and_stores_key(self):
        user_id = uuid.uuid4()
        key = uuid.uuid4()
        created = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession(result=None)
        with patch.object(
            task_service, "create_task", AsyncMock(return_value=created)
        ) as create:
            task, is_new = await task_service.create_task_idempotent(
                db, self._payload(), user_id, key
            )
        self.assertTrue(is_new)
        self.assertIs(task, created)
        create.assert_awaited_once()
        self.assertEqual(create.await_args.kwargs["client_request_key"], key)

    async def test_retry_returns_original_without_creating(self):
        user_id = uuid.uuid4()
        key = uuid.uuid4()
        original = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession(result=original)
        with patch.object(
            task_service, "create_task", AsyncMock()
        ) as create:
            task, is_new = await task_service.create_task_idempotent(
                db, self._payload(), user_id, key
            )
        self.assertFalse(is_new)
        self.assertIs(task, original)
        create.assert_not_awaited()

    async def test_concurrent_submission_loser_returns_winner(self):
        user_id = uuid.uuid4()
        key = uuid.uuid4()
        winner = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession(result=None)
        db.execute = AsyncMock(
            side_effect=[FakeResult(None), FakeResult(winner)]
        )
        with patch.object(
            task_service,
            "create_task",
            AsyncMock(
                side_effect=IntegrityError(
                    "INSERT INTO tasks", {}, Exception("duplicate key")
                )
            ),
        ):
            task, is_new = await task_service.create_task_idempotent(
                db, self._payload(), user_id, key
            )
        self.assertFalse(is_new)
        self.assertIs(task, winner)
        db.rollback.assert_awaited_once()

    async def test_unrelated_integrity_error_reraises(self):
        db = FakeSession(result=None)
        with patch.object(
            task_service,
            "create_task",
            AsyncMock(
                side_effect=IntegrityError(
                    "INSERT INTO tasks", {}, Exception("duplicate key")
                )
            ),
        ):
            with self.assertRaises(IntegrityError):
                await task_service.create_task_idempotent(
                    db, self._payload(), uuid.uuid4(), uuid.uuid4()
                )

    async def test_fresh_key_always_creates(self):
        user_id = uuid.uuid4()
        first = SimpleNamespace(id=uuid.uuid4())
        second = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession(result=None)
        with patch.object(
            task_service, "create_task", AsyncMock(side_effect=[first, second])
        ) as create:
            task_one, new_one = await task_service.create_task_idempotent(
                db, self._payload(), user_id, uuid.uuid4()
            )
            task_two, new_two = await task_service.create_task_idempotent(
                db, self._payload(), user_id, uuid.uuid4()
            )
        self.assertTrue(new_one)
        self.assertTrue(new_two)
        self.assertIsNot(task_one, task_two)
        self.assertEqual(create.await_count, 2)


class CreateTaskRouteTests(unittest.IsolatedAsyncioTestCase):
    """Remediation §3B: the route honors Idempotency-Key, or ignores it."""

    def _request(self, headers):
        return SimpleNamespace(headers=headers)

    async def test_malformed_key_is_rejected(self):
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as raised:
            await task_routers.create_task_route(
                TaskCreate(title="Call mum"),
                self._request({"idempotency-key": "not-a-uuid"}),
                FakeSession(),
                _user(),
            )
        self.assertEqual(raised.exception.status_code, 422)

    async def test_key_routes_to_idempotent_create(self):
        key = uuid.uuid4()
        task = SimpleNamespace(id=uuid.uuid4())
        with (
            patch.object(
                task_service,
                "create_task_idempotent",
                AsyncMock(return_value=(task, False)),
            ) as helper,
            patch.object(
                task_routers, "_serialize_task", Mock(return_value={"ok": True})
            ),
        ):
            response = await task_routers.create_task_route(
                TaskCreate(title="Call mum"),
                self._request({"idempotency-key": str(key)}),
                FakeSession(),
                _user(),
            )
        self.assertEqual(response, {"ok": True})
        helper.assert_awaited_once()
        self.assertEqual(helper.await_args.args[3], key)

    async def test_missing_key_keeps_legacy_path(self):
        task = SimpleNamespace(id=uuid.uuid4())
        with (
            patch.object(
                task_service, "create_task", AsyncMock(return_value=task)
            ) as create,
            patch.object(
                task_service, "create_task_idempotent", AsyncMock()
            ) as helper,
            patch.object(
                task_routers, "_serialize_task", Mock(return_value={"ok": True})
            ),
        ):
            await task_routers.create_task_route(
                TaskCreate(title="Call mum"),
                self._request({}),
                FakeSession(),
                _user(),
            )
        create.assert_awaited_once()
        helper.assert_not_awaited()


class PendingIntegrityTests(unittest.IsolatedAsyncioTestCase):
    """Remediation §3C: one execution per proposal, safe replays."""

    def _pending(self, **overrides):
        values = {
            "id": uuid.uuid4(),
            "status": "pending",
            "tool_name": "create_task",
            "arguments": {"title": "Call mum"},
            "summary": 'Add task "Call mum"?',
            "outcome": None,
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    async def test_double_confirm_executes_once_and_replays_outcome(self):
        pending = self._pending()
        db = FakeSession(result=pending)
        with patch.object(
            action_service,
            "execute_tool",
            AsyncMock(
                return_value={
                    "status": "created",
                    "task_id": str(uuid.uuid4()),
                    "title": "Call mum",
                }
            ),
        ) as execute:
            first = await action_service.confirm_pending_action(
                db, _user(), pending.id
            )
            second = await action_service.confirm_pending_action(
                db, _user(), pending.id
            )
        self.assertEqual(first["status"], "created")
        self.assertEqual(second["status"], "created")
        self.assertTrue(second["already_resolved"])
        execute.assert_awaited_once()

    async def test_failed_confirm_keeps_proposal_open_for_retry(self):
        pending = self._pending()
        db = FakeSession(result=pending)
        created_id = str(uuid.uuid4())
        with patch.object(
            action_service,
            "execute_tool",
            AsyncMock(
                side_effect=[
                    {"status": "error", "reason": "boom"},
                    {
                        "status": "created",
                        "task_id": created_id,
                        "title": "Call mum",
                    },
                ]
            ),
        ) as execute:
            failed = await action_service.confirm_pending_action(
                db, _user(), pending.id
            )
            # The failure rolled back; the proposal is still open.
            pending.status = "pending"
            pending.outcome = None
            retried = await action_service.confirm_pending_action(
                db, _user(), pending.id
            )
        self.assertEqual(
            failed,
            {
                "status": "error",
                "error_code": "backend_unavailable",
                "reason": "boom",
                "retryable": True,
            },
        )
        self.assertEqual(retried["status"], "created")
        self.assertEqual(execute.await_count, 2)

    async def test_reject_after_confirm_is_rejected(self):
        db = FakeSession(result=None)
        outcome = await action_service.reject_pending_action(
            db, _user(), uuid.uuid4()
        )
        self.assertEqual(outcome["status"], "error")

    async def test_expired_proposal_never_executes(self):
        pending = self._pending(
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)
        )
        db = FakeSession(result=pending)
        with patch.object(
            action_service, "execute_tool", AsyncMock()
        ) as execute:
            outcome = await action_service.confirm_pending_action(
                db, _user(), pending.id
            )
        self.assertEqual(outcome["status"], "expired")
        self.assertEqual(pending.status, "expired")
        execute.assert_not_awaited()


class ReminderDefaultMatrixTests(unittest.IsolatedAsyncioTestCase):
    """Remediation §4D: only the chat path invents the 30-minute default."""

    async def test_service_create_invents_no_reminder(self):
        db = FakeSession()
        with patch.object(task_service, "log_task_event", AsyncMock()):
            task = await task_service.create_task(
                db,
                TaskCreate(
                    title="Call mum",
                    due_date=datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc),
                ),
                uuid.uuid4(),
            )
        self.assertIsNone(task.reminder_time)
        self.assertEqual(
            task.due_date, datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc)
        )

    async def test_manual_all_day_shape_is_stored_verbatim(self):
        db = FakeSession()
        with patch.object(task_service, "log_task_event", AsyncMock()):
            task = await task_service.create_task(
                db,
                TaskCreate(
                    title="Call mum",
                    due_date=datetime(2026, 12, 13, 22, 59, 59, 999000, tzinfo=timezone.utc),
                    due_date_is_all_day=True,
                ),
                uuid.uuid4(),
            )
        self.assertTrue(task.due_date_is_all_day)
        self.assertIsNone(task.reminder_time)

    async def test_patch_without_reminder_leaves_none(self):
        task = _task(reminder_time=None)
        db = FakeSession(result=task)
        updated = await task_service.update_task(
            db, task.id, TaskUpdate(priority="high"), uuid.uuid4()
        )
        self.assertIs(updated, task)
        self.assertIsNone(task.reminder_time)

    async def test_chat_create_unscheduled_gets_no_reminder(self):
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {"title": "Call mum"},
            request_message="Add a task to call mum",
            now=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        )
        self.assertNotIn("reminder_time", normalized)
        self.assertNotIn("due_date", normalized)

    async def test_reschedule_without_reminder_keeps_none(self):
        task = _task(reminder_time=None)
        db = FakeSession(result=task)
        with patch.object(task_service, "log_task_event", AsyncMock()):
            updated = await task_service.reschedule_task(
                db,
                task.id,
                uuid.uuid4(),
                datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc),
                None,
            )
        self.assertIsNone(updated.reminder_time)

    async def test_snooze_default_is_ten_minutes(self):
        task = _task(
            due_date=datetime.now(timezone.utc) + timedelta(days=5),
            reminder_time=None,
            is_reminder_sent=False,
        )
        db = FakeSession()
        db.execute = AsyncMock(
            side_effect=[FakeResult(task), FakeResult("Africa/Lagos")]
        )
        before = datetime.now(timezone.utc)
        with patch.object(task_service, "log_task_event", AsyncMock()):
            updated = await task_service.snooze_task(db, task.id, uuid.uuid4())
        after = datetime.now(timezone.utc)
        self.assertIsNotNone(updated.reminder_time)
        self.assertGreaterEqual(updated.reminder_time, before + timedelta(minutes=10))
        self.assertLessEqual(updated.reminder_time, after + timedelta(minutes=10))
        self.assertFalse(updated.is_reminder_sent)


class TimezoneFreshnessTests(unittest.TestCase):
    """Remediation §4E: the current device zone wins over a stale stored one."""

    def test_valid_request_zone_wins_and_refreshes_stored(self):
        user = _user(tz="Africa/Lagos")
        effective = apply_request_timezone(user, "America/New_York")
        self.assertEqual(effective, "America/New_York")
        self.assertEqual(user.last_active_timezone, "America/New_York")

    def test_missing_request_zone_keeps_stored(self):
        user = _user(tz="Europe/Berlin")
        for missing in (None, ""):
            with self.subTest(missing=missing):
                self.assertEqual(apply_request_timezone(user, missing), "Europe/Berlin")
                self.assertEqual(user.last_active_timezone, "Europe/Berlin")

    def test_invalid_request_zone_falls_back_without_overwriting(self):
        user = _user(tz="Africa/Lagos")
        effective = apply_request_timezone(user, "Mars/Olympus")
        self.assertEqual(effective, "Africa/Lagos")
        self.assertEqual(user.last_active_timezone, "Africa/Lagos")

    def test_no_zone_anywhere_falls_back_to_lagos(self):
        user = _user(tz=None)
        self.assertEqual(apply_request_timezone(user, None), "Africa/Lagos")
        self.assertEqual(apply_request_timezone(user, "nope"), "Africa/Lagos")

    def test_same_wall_clock_differs_by_zone_at_midnight(self):
        # Midnight Dec 15 in Lagos is still Dec 14 in UTC; in New York it is
        # Dec 15 morning UTC. A stale zone would schedule the wrong day.
        lagos = tool_executor._parse_due_date("2026-12-15T00:00:00", _user("Africa/Lagos"))
        york = tool_executor._parse_due_date(
            "2026-12-15T00:00:00", _user("America/New_York")
        )
        self.assertEqual(lagos, datetime(2026, 12, 14, 23, 0, tzinfo=timezone.utc))
        self.assertEqual(york, datetime(2026, 12, 15, 5, 0, tzinfo=timezone.utc))


class OverdueParityTests(unittest.IsolatedAsyncioTestCase):
    """Remediation §4F: one day-granular overdue definition everywhere."""

    def test_same_evening_timed_task_is_not_overdue(self):
        today_start = datetime(2026, 10, 14, 23, 0, tzinfo=timezone.utc)
        task = SimpleNamespace(
            due_date=datetime(2026, 10, 15, 16, 15, tzinfo=timezone.utc),
            due_date_is_all_day=False,
        )
        self.assertFalse(_is_overdue(task, today_start))

    def test_yesterday_timed_task_is_overdue(self):
        today_start = datetime(2026, 10, 14, 23, 0, tzinfo=timezone.utc)
        task = SimpleNamespace(
            due_date=datetime(2026, 10, 14, 16, 15, tzinfo=timezone.utc),
            due_date_is_all_day=False,
        )
        self.assertTrue(_is_overdue(task, today_start))

    def test_unscheduled_task_is_never_overdue(self):
        today_start = datetime(2026, 10, 14, 23, 0, tzinfo=timezone.utc)
        task = SimpleNamespace(due_date=None, due_date_is_all_day=False)
        self.assertFalse(_is_overdue(task, today_start))

    async def test_overdue_query_uses_device_zone_midnight(self):
        from zoneinfo import ZoneInfo

        db = FakeSession(result=None)
        await task_service.get_overdue_tasks(
            db, uuid.uuid4(), timezone_name="Pacific/Kiritimati"
        )
        statement = db.execute.await_args.args[0]
        boundaries = [
            value
            for value in statement.compile().params.values()
            if isinstance(value, datetime) and value.tzinfo is not None
        ]
        self.assertEqual(len(boundaries), 1)
        boundary = boundaries[0]
        # Start of today in the device zone: midnight wall time there.
        local = boundary.astimezone(ZoneInfo("Pacific/Kiritimati"))
        self.assertEqual((local.hour, local.minute, local.second), (0, 0, 0))


class CardDecisionPersistenceTests(unittest.IsolatedAsyncioTestCase):
    """P0.2: card taps persist their verified outcome to history."""

    def _db(self, pending, recorded, conversation):
        db = FakeSession()
        db.execute = AsyncMock(side_effect=[
            FakeResult(pending),
            FakeResult(recorded),
            FakeResult(conversation),
        ])
        return db

    def _pending(self, summary='Add task "meditate"'):
        return SimpleNamespace(
            id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            summary=summary,
        )

    async def test_confirm_records_verified_outcome(self):
        from app.ai.models import AIInteraction

        pending = self._pending()
        user = SimpleNamespace(id=pending.user_id)
        conversation = SimpleNamespace(
            id=pending.conversation_id,
            updated_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        )
        db = self._db(pending, [], conversation)
        outcome = {"status": "created", "title": "meditate"}
        interaction = await ai_service.record_card_decision(
            db, user, pending.id, "confirm", outcome
        )
        self.assertIsInstance(interaction, AIInteraction)
        self.assertEqual(interaction.user_id, user.id)
        self.assertEqual(interaction.conversation_id, pending.conversation_id)
        self.assertEqual(interaction.intent, "task_action_card_decision")
        self.assertIn("Confirmed", interaction.question)
        self.assertIn("meditate", interaction.question)
        self.assertIn("meditate", interaction.response)
        self.assertIn("added", interaction.response)
        self.assertEqual(interaction.resolved_action_id, pending.id)
        self.assertEqual(interaction.resolved_action_status, "created")
        self.assertTrue(interaction.tool_used)
        db.commit.assert_awaited_once()
        self.assertGreater(
            conversation.updated_at, datetime(2020, 1, 1, tzinfo=timezone.utc)
        )

    async def test_reject_records_cancellation(self):
        pending = self._pending()
        user = SimpleNamespace(id=pending.user_id)
        db = self._db(pending, [], None)
        outcome = {"status": "rejected"}
        interaction = await ai_service.record_card_decision(
            db, user, pending.id, "reject", outcome
        )
        self.assertIn("Rejected", interaction.question)
        self.assertIn("Nothing was changed", interaction.response)
        self.assertEqual(interaction.resolved_action_status, "rejected")

    async def test_repeat_tap_after_terminal_outcome_records_nothing(self):
        pending = self._pending()
        user = SimpleNamespace(id=pending.user_id)
        recorded = [
            SimpleNamespace(
                resolved_action_id=pending.id, resolved_action_status="created"
            )
        ]
        db = self._db(pending, recorded, None)
        outcome = {"status": "created", "already_resolved": True}
        interaction = await ai_service.record_card_decision(
            db, user, pending.id, "confirm", outcome
        )
        self.assertIsNone(interaction)
        db.add.assert_not_called()
        db.commit.assert_not_awaited()

    async def test_retry_after_failed_attempt_records_again(self):
        pending = self._pending()
        user = SimpleNamespace(id=pending.user_id)
        recorded = [
            SimpleNamespace(
                resolved_action_id=pending.id, resolved_action_status="pending"
            )
        ]
        db = self._db(pending, recorded, None)
        outcome = {"status": "created", "title": "meditate"}
        interaction = await ai_service.record_card_decision(
            db, user, pending.id, "confirm", outcome
        )
        self.assertIsNotNone(interaction)
        self.assertIn("meditate", interaction.response)
        db.commit.assert_awaited_once()

    async def test_expired_outcome_is_recorded_accurately(self):
        pending = self._pending()
        user = SimpleNamespace(id=pending.user_id)
        db = self._db(pending, [], None)
        outcome = {"status": "expired"}
        interaction = await ai_service.record_card_decision(
            db, user, pending.id, "confirm", outcome
        )
        self.assertIn("expired", interaction.response)
        self.assertEqual(interaction.resolved_action_status, "expired")

    async def test_missing_pending_records_nothing(self):
        user = _user()
        db = self._db(None, [], None)
        interaction = await ai_service.record_card_decision(
            db, user, uuid.uuid4(), "confirm", {"status": "created"}
        )
        self.assertIsNone(interaction)
        db.add.assert_not_called()
