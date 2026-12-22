"""Correction, reminder-clarification, and confirmation sequences.

End-to-end conversation sequences through handle_chat against a stateful
in-memory session. Gemini is scripted per turn and task execution is faked
at the execute_tool boundary; everything else — branch wiring, drafts,
the correction merge, confirm/reject/expire, twins, stale messaging —
runs real. No real Gemini calls, no database server.
"""
import os
import re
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
from app.ai import service as ai_service  # noqa: E402
from app.ai import tool_executor  # noqa: E402
from app.ai.models import PendingAction  # noqa: E402

LAGOS = ZoneInfo("Africa/Lagos")
_UUID_RE = (
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


class _Result:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        if isinstance(self.value, list):
            return self.value[0] if self.value else None
        return self.value

    def scalars(self):
        return self

    def all(self):
        if isinstance(self.value, list):
            return self.value
        return [] if self.value is None else [self.value]

    def first(self):
        # AI-processing access check: consent on, feature on.
        return (True, True)


class SequenceDB:
    """In-memory session routing the chat path's real queries by shape."""

    def __init__(self, user_id, conversation_id):
        self.user_id = user_id
        self.conversation_id = conversation_id
        self.actions = {}
        self.turns = []

    async def execute(self, statement, params=None):
        try:
            sql = str(statement.compile(compile_kwargs={"literal_binds": True}))
        except Exception:
            sql = str(statement)
        if "pending_actions" in sql:
            return _Result(self._route_actions(sql))
        if "ai_interactions" in sql:
            return _Result(self._route_turn(sql))
        return _Result(None)

    async def commit(self):
        return None

    async def rollback(self):
        return None

    async def flush(self):
        return None

    def add(self, obj):
        # Turns first: interactions also carry tool_name/status columns.
        if hasattr(obj, "question"):
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()
            self.turns.append(
                SimpleNamespace(
                    pending_action_id=getattr(obj, "pending_action_id", None),
                    resolved_action_id=getattr(obj, "resolved_action_id", None),
                    resolved_action_status=getattr(
                        obj, "resolved_action_status", None
                    ),
                    question=getattr(obj, "question", None),
                    response=getattr(obj, "response", None),
                )
            )
        elif hasattr(obj, "tool_name") and hasattr(obj, "status"):
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()
            if getattr(obj, "created_at", None) is None:
                obj.created_at = datetime.now(timezone.utc)
            self.actions[obj.id] = obj

    def _ids_in(self, sql):
        found = []
        for match in re.findall(_UUID_RE, sql):
            try:
                found.append(uuid.UUID(match))
            except ValueError:
                pass
        # literal_binds renders UUIDs without dashes; a 64-char
        # fingerprint must never match as two halves.
        for match in re.findall(
            r"(?<![0-9a-fA-F-])([0-9a-fA-F]{32})(?![0-9a-fA-F-])", sql
        ):
            try:
                found.append(uuid.UUID(match))
            except ValueError:
                pass
        return found

    def _live(self, status, user_id=None):
        now = datetime.now(timezone.utc)
        owner = user_id or self.user_id
        return [
            action
            for action in self.actions.values()
            if action.user_id == owner
            and action.conversation_id == self.conversation_id
            and action.status == status
            and action.expires_at is not None
            and action.expires_at > now
        ]

    def _user_in(self, sql):
        for action_id in self._ids_in(sql):
            if (
                action_id not in self.actions
                and action_id != self.conversation_id
            ):
                return action_id
        return self.user_id

    def _route_actions(self, sql):
        lowered = sql.lower()
        owner = self._user_in(sql)
        if "'clarifying'" in sql:
            rows = sorted(
                self._live("clarifying", owner),
                key=lambda action: action.created_at,
                reverse=True,
            )
            return rows[:1]
        if "action_fingerprint = '" in sql:
            match = re.search(r"action_fingerprint = '([0-9a-f]{64})'", sql)
            fingerprint = match.group(1) if match else None
            for action in self._live("pending", owner):
                if action.action_fingerprint == fingerprint:
                    return action
            return None
        if "for update" in lowered:
            for action_id in self._ids_in(sql):
                action = self.actions.get(action_id)
                if action is not None and action.user_id == owner:
                    return action
            return None
        if " in (" in lowered or " in(" in lowered:
            return [
                self.actions[action_id]
                for action_id in self._ids_in(sql)
                if action_id in self.actions
                and self.actions[action_id].user_id == owner
            ]
        if "'pending'" in sql:
            rows = sorted(
                self._live("pending", owner),
                key=lambda action: action.created_at,
                reverse=True,
            )
            return rows[:2]
        rows = [
            self.actions[action_id]
            for action_id in self._ids_in(sql)
            if action_id in self.actions
            and self.actions[action_id].user_id == owner
        ]
        return rows

    def _route_turn(self, sql):
        wanted = set(self._ids_in(sql))
        for turn in reversed(self.turns):
            if turn.pending_action_id in wanted:
                return turn.question
        return None

    def live_pending(self):
        return self._live("pending")


def _coaching(**overrides):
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


def _tool_call(name, args):
    return {"text": None, "tool_call": {"name": name, "args": args}}


class SequenceHarness(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.user = SimpleNamespace(
            id=uuid.uuid4(), last_active_timezone="Africa/Lagos"
        )
        self.conversation = SimpleNamespace(
            id=uuid.uuid4(), updated_at=datetime.now(timezone.utc)
        )
        self.db = SequenceDB(self.user.id, self.conversation.id)
        self.executions = []
        local_now = datetime.now(timezone.utc).astimezone(LAGOS)
        self.tomorrow = (local_now + timedelta(days=1)).date()
        self.day_label = self.tomorrow.strftime("%a %d %b")

    async def _fake_execute_tool(self, db, user, tool_name, arguments, **kwargs):
        self.executions.append(
            {"tool": tool_name, "arguments": dict(arguments)}
        )
        outcome = {
            "status": "created",
            "task_id": str(uuid.uuid4()),
            "title": arguments.get("title", "Task"),
        }
        if isinstance(arguments.get("reminder_time"), str):
            outcome["reminder_time"] = arguments["reminder_time"]
        return outcome

    def _staged(self):
        rows = self.db.live_pending()
        self.assertEqual(len(rows), 1)
        return rows[0]

    def _local(self, raw):
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=LAGOS)
        return parsed.astimezone(LAGOS)

    async def _run(self, script):
        """Run [(message, coaching|None, model|None)] turns.

        Turns that resolve deterministically (confirmations, draft
        answers, cancellations) take None and must never reach Gemini:
        an unexpected coaching call exhausts the scripted list and fails
        the test.
        """
        coachings = [coaching for _, coaching, _ in script if coaching]
        models = [model for _, _, model in script if model]
        responses = []
        coaching_mock = AsyncMock(side_effect=coachings)
        # Sync mock: the service runs the model via asyncio.to_thread.
        model_mock = Mock(side_effect=models)
        patches = [
            patch.object(
                ai_service, "continue_conversation",
                new=AsyncMock(return_value=self.conversation),
            ),
            patch.object(
                ai_service, "load_recent_turns",
                new=AsyncMock(side_effect=lambda *a, **k: list(self.db.turns)),
            ),
            patch.object(
                ai_service, "assemble_coaching_context", new=coaching_mock
            ),
            patch.object(
                ai_service.gemini, "generate_chat_response_with_tools",
                new=model_mock,
            ),
            patch.object(
                action_service, "execute_tool", new=self._fake_execute_tool
            ),
        ]
        for entered in patches:
            entered.start()
        try:
            for message, _, _ in script:
                responses.append(
                    await ai_service.handle_chat(
                        self.db, self.user, message,
                        conversation_id=self.conversation.id,
                    )
                )
        finally:
            for entered in patches:
                entered.stop()
        self.assertEqual(coaching_mock.await_count, len(coachings))
        self.assertEqual(model_mock.call_count, len(models))
        return responses


class ExplicitReminderSequences(SequenceHarness):
    async def test_omitted_reminder_time_is_inferred_not_shifted(self):
        """'Remind me ... at 2pm' means 2 PM even when the model omits it."""
        message = "Remind me to call mum tomorrow at 2pm"
        due = f"{self.tomorrow.isoformat()}T14:00:00"
        (first,) = await self._run([
            (
                message,
                _coaching(action_request_message=message),
                _tool_call(
                    "create_task",
                    {"title": "Call mum", "due_date": due},
                ),
            ),
        ])
        staged = self._staged()
        self.assertEqual(self._local(staged.arguments["due_date"]).hour, 14)
        reminder = self._local(staged.arguments["reminder_time"])
        self.assertEqual((reminder.date(), reminder.hour), (self.tomorrow, 14))
        self.assertIn("2:00 PM", staged.summary)
        self.assertNotIn("30 minutes before", staged.summary)
        self.assertIsNotNone(first.pending_action_id)
        (second,) = await self._run([("Yes", None, None)])
        self.assertEqual(second.resolved_action_status, "created")
        self.assertEqual(len(self.executions), 1)
        executed = self._local(self.executions[0]["arguments"]["reminder_time"])
        self.assertEqual((executed.date(), executed.hour), (self.tomorrow, 14))

    async def test_invalid_reminder_stages_draft_completed_by_short_answer(self):
        """A date-only reminder asks once; '2 pm tomorrow' completes it."""
        message = "Remind me to call mum tomorrow at 2pm"
        due = f"{self.tomorrow.isoformat()}T14:00:00"
        (first,) = await self._run([
            (
                message,
                _coaching(action_request_message=message),
                _tool_call(
                    "create_task",
                    {
                        "title": "Call mum",
                        "due_date": due,
                        "reminder_time": self.tomorrow.isoformat(),
                    },
                ),
            ),
        ])
        self.assertIn("Please say when I should remind you.", first.message)
        self.assertIsNone(first.pending_action_id)
        self.assertEqual(len(self.executions), 0)
        (second,) = await self._run([("2 pm tomorrow", None, None)])
        # One row total: the draft promoted, never duplicated.
        self.assertEqual(len(self.db.actions), 1)
        staged = self._staged()
        reminder = self._local(staged.arguments["reminder_time"])
        self.assertEqual((reminder.date(), reminder.hour), (self.tomorrow, 14))
        self.assertNotIn("30 minutes before", staged.summary)
        self.assertIsNotNone(second.pending_action_id)
        (third,) = await self._run([("Yes", None, None)])
        self.assertEqual(third.resolved_action_status, "created")
        self.assertEqual(len(self.executions), 1)
        executed = self._local(self.executions[0]["arguments"]["reminder_time"])
        self.assertEqual((executed.date(), executed.hour), (self.tomorrow, 14))

    async def test_date_question_answered_by_tomorrow_completes_card(self):
        """'Remind me ... at 2pm' (no date) asks once, then cards."""
        message = "Remind me to call mum at 2pm"
        due = f"{self.tomorrow.isoformat()}T14:00:00"
        (first,) = await self._run([
            (
                message,
                _coaching(action_request_message=message),
                _tool_call(
                    "create_task",
                    {
                        "title": "Call mum",
                        "due_date": due,
                        "reminder_time": due,
                    },
                ),
            ),
        ])
        self.assertIn("What date should I use", first.message)
        self.assertIsNone(first.pending_action_id)
        (second,) = await self._run([("tomorrow", None, None)])
        self.assertEqual(len(self.db.actions), 1)
        staged = self._staged()
        self.assertEqual(
            self._local(staged.arguments["due_date"]).date(), self.tomorrow
        )
        self.assertEqual(
            self._local(staged.arguments["reminder_time"]).hour, 14
        )
        self.assertIsNotNone(second.pending_action_id)
        (third,) = await self._run([("Yes", None, None)])
        self.assertEqual(third.resolved_action_status, "created")
        self.assertEqual(len(self.executions), 1)

    async def test_time_only_request_borrows_clock_after_date_answer(self):
        """'Stretch at 2pm' (no date) asks once, then cards tomorrow 2 PM."""
        message = "Add a task to stretch at 2pm"
        (first,) = await self._run([
            (
                message,
                _coaching(action_request_message=message),
                _tool_call("create_task", {"title": "Stretch"}),
            ),
        ])
        self.assertIn("What date should I use", first.message)
        self.assertIn("2:00 PM", first.message)
        self.assertIsNone(first.pending_action_id)
        (second,) = await self._run([("tomorrow", None, None)])
        self.assertEqual(len(self.db.actions), 1)
        staged = self._staged()
        due = self._local(staged.arguments["due_date"])
        self.assertEqual((due.date(), due.hour), (self.tomorrow, 14))
        self.assertIsNotNone(second.pending_action_id)
        (third,) = await self._run([("Yes", None, None)])
        self.assertEqual(third.resolved_action_status, "created")
        self.assertEqual(len(self.executions), 1)

    async def test_yes_with_open_draft_reprompts_without_executing(self):
        """'Yes' answers nothing until the draft has its missing detail."""
        message = "Remind me to call mum at 2pm"
        due = f"{self.tomorrow.isoformat()}T14:00:00"
        (first,) = await self._run([
            (
                message,
                _coaching(action_request_message=message),
                _tool_call(
                    "create_task",
                    {
                        "title": "Call mum",
                        "due_date": due,
                        "reminder_time": due,
                    },
                ),
            ),
        ])
        (second,) = await self._run([("Yes", None, None)])
        self.assertIn("What date should I use", second.message)
        self.assertIsNone(second.pending_action_id)
        self.assertEqual(len(self.executions), 0)
        (third,) = await self._run([("tomorrow", None, None)])
        self.assertIsNotNone(third.pending_action_id)
        (fourth,) = await self._run([("Yes", None, None)])
        self.assertEqual(fourth.resolved_action_status, "created")
        self.assertEqual(len(self.executions), 1)

    async def test_draft_cancel_then_yes_executes_nothing(self):
        """'Never mind' drops the draft; a later 'Yes' finds nothing."""
        message = "Remind me to call mum at 2pm"
        due = f"{self.tomorrow.isoformat()}T14:00:00"
        (first,) = await self._run([
            (
                message,
                _coaching(action_request_message=message),
                _tool_call(
                    "create_task",
                    {
                        "title": "Call mum",
                        "due_date": due,
                        "reminder_time": due,
                    },
                ),
            ),
        ])
        (second,) = await self._run([("never mind", None, None)])
        (third,) = await self._run([
            (
                "Yes",
                _coaching(action_request_message="Yes"),
                {"text": "Anything else I can help with?", "tool_call": None},
            ),
        ])
        self.assertIn("Nothing was changed", second.message)
        rows = list(self.db.actions.values())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].status, "cancelled")
        self.assertEqual(third.message, "Anything else I can help with?")
        self.assertEqual(len(self.executions), 0)


class CorrectionSequences(SequenceHarness):
    async def test_time_correction_keeps_date_and_refreshes_default(self):
        """'Set the time to 2 pm' moves due; the default follows."""
        first_message = "Call mum tomorrow at 10am"
        first_due = f"{self.tomorrow.isoformat()}T10:00:00"
        (first,) = await self._run([
            (
                first_message,
                _coaching(action_request_message=first_message),
                _tool_call(
                    "create_task",
                    {"title": "Call mum", "due_date": first_due},
                ),
            ),
        ])
        original = self._staged()
        self.assertEqual(
            self._local(original.arguments["reminder_time"]).hour, 9
        )
        self.assertIn("9:30 AM", original.summary)
        correction = "Set the time to 2 pm"
        (second,) = await self._run([
            (
                correction,
                _coaching(action_request_message=correction),
                _tool_call(
                    "create_task",
                    {
                        "title": "Call mum",
                        "due_date": f"{self.tomorrow.isoformat()}T14:00:00",
                    },
                ),
            ),
        ])
        self.assertEqual(original.status, "superseded")
        revised = self._staged()
        self.assertNotEqual(revised.id, original.id)
        self.assertEqual(revised.arguments["title"], "Call mum")
        self.assertEqual(
            self._local(revised.arguments["due_date"]).hour, 14
        )
        self.assertEqual(
            self._local(revised.arguments["due_date"]).date(), self.tomorrow
        )
        self.assertEqual(
            self._local(revised.arguments["reminder_time"]).hour, 13
        )
        self.assertIn("2:00 PM", revised.summary)
        self.assertIn("1:30 PM", revised.summary)
        self.assertEqual(
            second.pending_action_id,
            action_service.opaque_action_reference(self.user.id, revised.id),
        )
        (third,) = await self._run([("Yes", None, None)])
        self.assertEqual(third.resolved_action_status, "created")
        self.assertEqual(len(self.executions), 1)
        self.assertEqual(
            self.executions[0]["arguments"]["title"], "Call mum"
        )

    async def test_explicit_reminder_survives_due_correction(self):
        """Moving the deadline never resets a user-chosen reminder."""
        first_message = "Remind me to call mum tomorrow at 2pm"
        first_due = f"{self.tomorrow.isoformat()}T14:00:00"
        (first,) = await self._run([
            (
                first_message,
                _coaching(action_request_message=first_message),
                _tool_call(
                    "create_task",
                    {
                        "title": "Call mum",
                        "due_date": first_due,
                        "reminder_time": first_due,
                    },
                ),
            ),
        ])
        original = self._staged()
        correction = "Move it to 3pm"
        (second,) = await self._run([
            (
                correction,
                _coaching(action_request_message=correction),
                _tool_call(
                    "create_task",
                    {
                        "title": "Call mum",
                        "due_date": f"{self.tomorrow.isoformat()}T15:00:00",
                    },
                ),
            ),
        ])
        self.assertEqual(original.status, "superseded")
        revised = self._staged()
        self.assertEqual(
            self._local(revised.arguments["due_date"]).hour, 15
        )
        kept = self._local(revised.arguments["reminder_time"])
        self.assertEqual((kept.date(), kept.hour), (self.tomorrow, 14))
        self.assertNotIn("30 minutes before", revised.summary)

    async def test_model_dropping_time_falls_back_to_message_clock(self):
        """A date-only model value cannot strip the stated 2 PM."""
        first_message = "Call mum tomorrow at 10am"
        (first,) = await self._run([
            (
                first_message,
                _coaching(action_request_message=first_message),
                _tool_call(
                    "create_task",
                    {
                        "title": "Call mum",
                        "due_date": f"{self.tomorrow.isoformat()}T10:00:00",
                    },
                ),
            ),
        ])
        original = self._staged()
        correction = "Move it to 2pm"
        (second,) = await self._run([
            (
                correction,
                _coaching(action_request_message=correction),
                _tool_call(
                    "create_task",
                    {
                        "title": "Call mum",
                        "due_date": self.tomorrow.isoformat(),
                    },
                ),
            ),
        ])
        revised = self._staged()
        due = self._local(revised.arguments["due_date"])
        self.assertEqual((due.date(), due.hour), (self.tomorrow, 14))
        self.assertIn("2:00 PM", second.message)

    async def test_reminder_only_correction_keeps_deadline(self):
        """'Change the reminder to 1 PM' leaves due date and title alone."""
        first_message = "Call mum tomorrow at 2pm"
        first_due = f"{self.tomorrow.isoformat()}T14:00:00"
        (first,) = await self._run([
            (
                first_message,
                _coaching(action_request_message=first_message),
                _tool_call(
                    "create_task",
                    {"title": "Call mum", "due_date": first_due},
                ),
            ),
        ])
        original = self._staged()
        correction = "Change the reminder to 1 PM"
        (second,) = await self._run([
            (
                correction,
                _coaching(action_request_message=correction),
                _tool_call(
                    "create_task",
                    {
                        "title": "Call mum",
                        "due_date": first_due,
                        "reminder_time": (
                            f"{self.tomorrow.isoformat()}T13:00:00"
                        ),
                    },
                ),
            ),
        ])
        self.assertEqual(original.status, "superseded")
        revised = self._staged()
        self.assertEqual(revised.arguments["title"], "Call mum")
        self.assertEqual(
            self._local(revised.arguments["due_date"]).hour, 14
        )
        self.assertEqual(
            self._local(revised.arguments["reminder_time"]).hour, 13
        )

    async def test_reminder_correction_without_model_args_uses_text(self):
        """The stated 1 PM wins even when the model sends title-only args."""
        first_message = "Call mum tomorrow at 2pm"
        first_due = f"{self.tomorrow.isoformat()}T14:00:00"
        (first,) = await self._run([
            (
                first_message,
                _coaching(action_request_message=first_message),
                _tool_call(
                    "create_task",
                    {"title": "Call mum", "due_date": first_due},
                ),
            ),
        ])
        original = self._staged()
        correction = "Change the reminder to 1 PM"
        (second,) = await self._run([
            (
                correction,
                _coaching(action_request_message=correction),
                _tool_call("create_task", {"title": "Call mum"}),
            ),
        ])
        self.assertEqual(original.status, "superseded")
        revised = self._staged()
        self.assertEqual(
            self._local(revised.arguments["due_date"]).hour, 14
        )
        self.assertEqual(
            self._local(revised.arguments["reminder_time"]).hour, 13
        )

    async def test_time_only_correction_without_date_asks_targeted(self):
        """A dateless proposal plus 'Set the time to 2 pm' asks for the date."""
        first_message = "Add reading to my tasks"
        (first,) = await self._run([
            (
                first_message,
                _coaching(action_request_message=first_message),
                _tool_call("create_task", {"title": "Reading"}),
            ),
        ])
        original = self._staged()
        correction = "Set the time to 2 pm"
        (second,) = await self._run([
            (
                correction,
                _coaching(action_request_message=correction),
                _tool_call("create_task", {"title": "Reading"}),
            ),
        ])
        self.assertIs(second.pending_action_id, None)
        self.assertIn("What date should I use", second.message)
        self.assertIn("2:00 PM", second.message)
        self.assertEqual(self._staged().id, original.id)
        self.assertEqual(original.status, "pending")

    async def test_impossible_correction_keeps_old_proposal_and_asks(self):
        """A reminder past the deadline keeps the live card and asks."""
        first_message = "Call mum tomorrow at 2pm"
        first_due = f"{self.tomorrow.isoformat()}T14:00:00"
        (first,) = await self._run([
            (
                first_message,
                _coaching(action_request_message=first_message),
                _tool_call(
                    "create_task",
                    {"title": "Call mum", "due_date": first_due},
                ),
            ),
        ])
        original = self._staged()
        correction = "Change the reminder to 5 PM"
        (second,) = await self._run([
            (
                correction,
                _coaching(action_request_message=correction),
                _tool_call("create_task", {"title": "Call mum"}),
            ),
        ])
        # No replacement: the original card is still the live proposal.
        self.assertIs(second.pending_action_id, None)
        self.assertIn("Please say when I should remind you.", second.message)
        self.assertEqual(self._staged().id, original.id)
        self.assertEqual(original.status, "pending")


class ConfirmationLifecycleSequences(SequenceHarness):
    async def test_double_yes_executes_exactly_once(self):
        message = "Call mum tomorrow at 2pm"
        (first,) = await self._run([
            (
                message,
                _coaching(action_request_message=message),
                _tool_call(
                    "create_task",
                    {
                        "title": "Call mum",
                        "due_date": f"{self.tomorrow.isoformat()}T14:00:00",
                    },
                ),
            ),
        ])
        (second,) = await self._run([("Yes", None, None)])
        (third,) = await self._run([
            (
                "Yes",
                _coaching(action_request_message="Yes"),
                {"text": "Done — I added it.", "tool_call": None},
            ),
        ])
        self.assertEqual(second.resolved_action_status, "created")
        self.assertEqual(len(self.executions), 1)
        # No proposal is open, so the model's success claim is replaced
        # instead of re-narrated.
        self.assertNotIn("added it", third.message)

    async def test_yes_after_rejection_executes_nothing(self):
        message = "Call mum tomorrow at 2pm"
        (first,) = await self._run([
            (
                message,
                _coaching(action_request_message=message),
                _tool_call(
                    "create_task",
                    {
                        "title": "Call mum",
                        "due_date": f"{self.tomorrow.isoformat()}T14:00:00",
                    },
                ),
            ),
        ])
        (second,) = await self._run([("No", None, None)])
        self.assertIn("Nothing was changed", second.message)
        (third,) = await self._run([
            (
                "Yes",
                _coaching(action_request_message="Yes"),
                {"text": "Anything else?", "tool_call": None},
            ),
        ])
        # The rejection turn carries no pending reference, so this is a
        # plain no-op turn — never a resurrection, never an execution.
        self.assertEqual(len(self.executions), 0)

    async def test_yes_on_expired_proposal_executes_nothing(self):
        row = PendingAction(
            id=uuid.uuid4(),
            user_id=self.user.id,
            conversation_id=self.conversation.id,
            tool_name="create_task",
            summary='Add task "Call mum"?',
            arguments={"title": "Call mum"},
            status="pending",
            expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        )
        self.db.add(row)
        self.db.turns.append(
            SimpleNamespace(
                pending_action_id=row.id,
                resolved_action_id=None,
                resolved_action_status=None,
                question="Call mum tomorrow at 2pm",
                response="Here is your proposal.",
            )
        )
        (only,) = await self._run([("Yes", None, None)])
        self.assertIn("expired", only.message)
        self.assertEqual(row.status, "expired")
        self.assertEqual(len(self.executions), 0)

    async def test_correction_then_yes_confirms_revision_once(self):
        """First Yes confirms the revised card; nothing re-proposes."""
        first_message = "Call mum tomorrow at 10am"
        (first,) = await self._run([
            (
                first_message,
                _coaching(action_request_message=first_message),
                _tool_call(
                    "create_task",
                    {
                        "title": "Call mum",
                        "due_date": f"{self.tomorrow.isoformat()}T10:00:00",
                    },
                ),
            ),
        ])
        correction = "Set the time to 2 pm"
        (second,) = await self._run([
            (
                correction,
                _coaching(action_request_message=correction),
                _tool_call(
                    "create_task",
                    {
                        "title": "Call mum",
                        "due_date": f"{self.tomorrow.isoformat()}T14:00:00",
                    },
                ),
            ),
        ])
        (third,) = await self._run([("Yes", None, None)])
        self.assertEqual(third.resolved_action_status, "created")
        self.assertEqual(len(self.executions), 1)
        executed = self._local(self.executions[0]["arguments"]["due_date"])
        self.assertEqual((executed.date(), executed.hour), (self.tomorrow, 14))


def _stored_due(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=LAGOS)


class MergeCorrectionTests(unittest.TestCase):
    def setUp(self):
        self.user = SimpleNamespace(
            id=uuid.uuid4(), last_active_timezone="Africa/Lagos"
        )
        self.now = datetime.now(timezone.utc)
        self.tomorrow = self.now.astimezone(LAGOS).date() + timedelta(days=1)

    def _merge(self, stored, new, message, **kwargs):
        return tool_executor.merge_correction_arguments(
            stored, new, message, self.user, "create_task",
            now=self.now, **kwargs,
        )

    def _stored(self, hour, reminder=None, **overrides):
        args = {
            "title": "Call mum",
            "due_date": _stored_due(self.tomorrow, hour)
            .astimezone(timezone.utc)
            .isoformat(),
            "priority": "MEDIUM",
        }
        if reminder is not None:
            args["reminder_time"] = reminder.astimezone(timezone.utc).isoformat()
        args.update(overrides)
        return args

    def test_time_only_change_keeps_stored_date(self):
        merged = self._merge(
            self._stored(10),
            {"due_date": f"{self.tomorrow.isoformat()}T14:00:00"},
            "Set the time to 2 pm",
        )
        self.assertEqual(
            merged["due_date"], f"{self.tomorrow.isoformat()}T14:00:00"
        )
        self.assertEqual(merged["title"], "Call mum")

    def test_message_clock_beats_contradicting_model_clock(self):
        merged = self._merge(
            self._stored(10),
            {"due_date": f"{self.tomorrow.isoformat()}T15:00:00"},
            "Set the time to 2 pm",
        )
        self.assertEqual(
            merged["due_date"], f"{self.tomorrow.isoformat()}T14:00:00"
        )

    def test_date_only_model_value_keeps_stored_clock(self):
        merged = self._merge(
            self._stored(10),
            {"due_date": self.tomorrow.isoformat()},
            "Move it to tomorrow",
        )
        self.assertEqual(
            merged["due_date"], f"{self.tomorrow.isoformat()}T10:00:00"
        )

    def test_reminder_clause_clock_never_moves_the_deadline(self):
        merged = self._merge(
            self._stored(14),
            {"title": "Call mum"},
            "Change the reminder to 1 PM",
        )
        self.assertEqual(
            merged["due_date"], f"{self.tomorrow.isoformat()}T14:00:00"
        )
        self.assertEqual(
            merged["reminder_time"], f"{self.tomorrow.isoformat()}T13:00:00"
        )

    def test_decline_drops_reminder_but_keeps_deadline(self):
        stored = self._stored(
            14, reminder=_stored_due(self.tomorrow, 13, 30)
        )
        merged = self._merge(stored, {"title": "Call mum"}, "No reminder")
        self.assertNotIn("reminder_time", merged)
        self.assertEqual(
            merged["due_date"], f"{self.tomorrow.isoformat()}T14:00:00"
        )

    def test_unschedule_drops_deadline(self):
        stored = self._stored(
            14, reminder=_stored_due(self.tomorrow, 13, 30)
        )
        merged = self._merge(
            stored, {"title": "Call mum"}, "Remove the deadline"
        )
        self.assertNotIn("due_date", merged)

    def test_all_day_request_drops_clock(self):
        merged = self._merge(
            self._stored(14),
            {"due_date": self.tomorrow.isoformat()},
            "Make it all day tomorrow",
        )
        self.assertEqual(merged["due_date"], self.tomorrow.isoformat())
        self.assertTrue(merged["due_date_is_all_day"])

    def test_stale_system_default_recomputes_but_explicit_stands(self):
        stale = self._stored(14, reminder=_stored_due(self.tomorrow, 13, 30))
        recomputed = self._merge(
            stale,
            {"due_date": f"{self.tomorrow.isoformat()}T16:00:00"},
            "Move it to 4pm",
            original_message="Call mum tomorrow at 2pm",
        )
        self.assertNotIn("reminder_time", recomputed)
        explicit = self._stored(14, reminder=_stored_due(self.tomorrow, 14))
        kept = self._merge(
            explicit,
            {"due_date": f"{self.tomorrow.isoformat()}T15:00:00"},
            "Move it to 3pm",
            original_message="Remind me to call mum tomorrow at 2pm",
        )
        self.assertEqual(
            kept["reminder_time"], explicit["reminder_time"]
        )
        # Without the original message, explicitness is unprovable.
        cautious = self._merge(
            stale,
            {"due_date": f"{self.tomorrow.isoformat()}T16:00:00"},
            "Move it to 4pm",
        )
        self.assertEqual(
            cautious["reminder_time"], stale["reminder_time"]
        )

    def test_title_priority_and_selectors_overlay(self):
        merged = self._merge(
            self._stored(14),
            {"title": "Call dad", "priority": "high"},
            "Actually call dad, high priority",
        )
        self.assertEqual(merged["title"], "Call dad")
        self.assertEqual(merged["priority"], "high")
        self.assertEqual(
            merged["due_date"], f"{self.tomorrow.isoformat()}T14:00:00"
        )

    def test_delete_correction_only_swaps_reference(self):
        user = self.user
        first = uuid.uuid4()
        merged = tool_executor.merge_correction_arguments(
            {"task_id": str(first)},
            {"task_name": "other task"},
            "No, the other one",
            user,
            "delete_task",
            now=self.now,
        )
        self.assertEqual(merged, {"task_name": "other task"})


class ExplicitInferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_silent_model_with_remind_clause_infers_that_time(self):
        user = SimpleNamespace(
            id=uuid.uuid4(), last_active_timezone="Africa/Lagos"
        )
        tomorrow = (
            datetime.now(timezone.utc).astimezone(LAGOS).date()
            + timedelta(days=1)
        )
        due = f"{tomorrow.isoformat()}T14:00:00"
        normalized, summary = await tool_executor.validate_confirmation_tool(
            None,
            user,
            "create_task",
            {"title": "Call mum", "due_date": due},
            request_message="Remind me to call mum tomorrow at 2pm",
        )
        reminder = datetime.fromisoformat(normalized["reminder_time"])
        self.assertEqual(
            reminder.astimezone(LAGOS).hour, 14
        )
        self.assertNotIn("30 minutes before", summary)

    async def test_silent_model_without_remind_clause_keeps_default(self):
        user = SimpleNamespace(
            id=uuid.uuid4(), last_active_timezone="Africa/Lagos"
        )
        tomorrow = (
            datetime.now(timezone.utc).astimezone(LAGOS).date()
            + timedelta(days=1)
        )
        due = f"{tomorrow.isoformat()}T14:00:00"
        normalized, summary = await tool_executor.validate_confirmation_tool(
            None,
            user,
            "create_task",
            {"title": "Call mum", "due_date": due},
            request_message="Create a task to call mum tomorrow at 2 PM",
        )
        reminder = datetime.fromisoformat(normalized["reminder_time"])
        self.assertEqual(
            (reminder.astimezone(LAGOS).hour, reminder.astimezone(LAGOS).minute),
            (13, 30),
        )
        self.assertIn("30 minutes before", summary)

    async def test_inference_rejects_reminder_after_deadline(self):
        user = SimpleNamespace(
            id=uuid.uuid4(), last_active_timezone="Africa/Lagos"
        )
        tomorrow = (
            datetime.now(timezone.utc).astimezone(LAGOS).date()
            + timedelta(days=1)
        )
        due = f"{tomorrow.isoformat()}T14:00:00"
        normalized, _ = await tool_executor.validate_confirmation_tool(
            None,
            user,
            "create_task",
            {"title": "Call mum", "due_date": due},
            request_message="Call mum tomorrow at 2pm. Remind me at 5pm",
        )
        # 5 PM is past the 2 PM deadline, so the default applies instead.
        reminder = datetime.fromisoformat(normalized["reminder_time"])
        self.assertEqual(
            (reminder.astimezone(LAGOS).hour, reminder.astimezone(LAGOS).minute),
            (13, 30),
        )


class StaleMessageTests(unittest.IsolatedAsyncioTestCase):
    async def _message_for(self, status):
        user = SimpleNamespace(id=uuid.uuid4())
        conversation_id = uuid.uuid4()
        db = SequenceDB(user.id, conversation_id)
        row = PendingAction(
            id=uuid.uuid4(),
            user_id=user.id,
            conversation_id=conversation_id,
            tool_name="create_task",
            summary="Add task?",
            arguments={"title": "Call mum"},
            status=status,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        db.add(row)
        turn = SimpleNamespace(pending_action_id=row.id)
        return await ai_service._stale_proposal_message(db, user.id, [turn])

    async def test_cancelled_and_rejected_name_cancellation(self):
        for status in ("rejected", "cancelled"):
            with self.subTest(status=status):
                message = await self._message_for(status)
                self.assertIn("was cancelled", message)

    async def test_superseded_points_at_revision(self):
        message = await self._message_for("superseded")
        self.assertIn("was revised", message)

    async def test_other_outcomes_keep_generic_wording(self):
        for status in ("confirmed", "expired"):
            with self.subTest(status=status):
                message = await self._message_for(status)
                self.assertIn("no longer waiting", message)

    async def test_missing_row_keeps_generic_wording(self):
        user = SimpleNamespace(id=uuid.uuid4())
        db = SequenceDB(user.id, uuid.uuid4())
        turn = SimpleNamespace(pending_action_id=uuid.uuid4())
        message = await ai_service._stale_proposal_message(db, user.id, [turn])
        self.assertIn("no longer waiting", message)


class ApplyCorrectionBailouts(unittest.IsolatedAsyncioTestCase):
    async def _planted(self, **overrides):
        user = SimpleNamespace(
            id=uuid.uuid4(), last_active_timezone="Africa/Lagos"
        )
        conversation_id = uuid.uuid4()
        db = SequenceDB(user.id, conversation_id)
        values = dict(
            id=uuid.uuid4(),
            user_id=user.id,
            conversation_id=conversation_id,
            tool_name="create_task",
            summary="Add task?",
            arguments={"title": "Call mum"},
            status="pending",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        values.update(overrides)
        row = PendingAction(**values)
        db.add(row)
        return db, user, row

    async def test_bails_on_selection_missing_foreign_and_dead_rows(self):
        db, user, row = await self._planted()
        now = datetime.now(timezone.utc)
        self.assertIsNone(
            await action_service.apply_correction(
                db, user, row.id, "select_task", {}, "the second one",
                now=now,
            )
        )
        self.assertIsNone(
            await action_service.apply_correction(
                db, user, uuid.uuid4(), "create_task", {}, "Move it",
                now=now,
            )
        )
        stranger = SimpleNamespace(
            id=uuid.uuid4(), last_active_timezone="Africa/Lagos"
        )
        self.assertIsNone(
            await action_service.apply_correction(
                db, stranger, row.id, "create_task", {}, "Move it", now=now
            )
        )
        self.assertIsNone(
            await action_service.apply_correction(
                db, user, row.id, "update_task", {}, "Move it", now=now
            )
        )

    async def test_bails_on_expired_and_resolved_rows(self):
        now = datetime.now(timezone.utc)
        db, user, row = await self._planted(
            expires_at=now - timedelta(minutes=1)
        )
        self.assertIsNone(
            await action_service.apply_correction(
                db, user, row.id, "create_task", {}, "Move it", now=now
            )
        )
        db, user, row = await self._planted(status="confirmed")
        self.assertIsNone(
            await action_service.apply_correction(
                db, user, row.id, "create_task", {}, "Move it", now=now
            )
        )
