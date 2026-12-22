"""P0 chat reliability: pending-first replies, honesty guards, bedtime scheduling.

Covers the critical remediation pass: natural confirmations/rejections are
resolved before Gemini runs, fabricated tool-availability excuses and
prose-only offers are replaced deterministically, and multi-time messages
(deadline + reminder) validate each clock against its own field.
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


def _user(tz="Africa/Lagos"):
    user = SimpleNamespace(id=uuid.uuid4())
    user.last_active_timezone = tz
    return user


def _pending_row(pending_id, status="pending", tool_name="create_task", arguments=None):
    return SimpleNamespace(
        id=pending_id,
        status=status,
        tool_name=tool_name,
        arguments=arguments if arguments is not None else {},
        summary='Add task "go to bed"?',
        outcome=None,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )


def _coaching(**overrides):
    values = dict(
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
    values.update(overrides)
    return SimpleNamespace(**values)


class PendingReplyClassifierTests(unittest.TestCase):
    def test_natural_confirmations(self):
        for message in (
            "Yes please",
            "Yes, please.",
            "I confirm",
            "Confirm that",
            "Looks good",
            "Go ahead with that",
            "Create it",
            "Please proceed",
            "Do it",
            "Yes, create it",
            "Confirmed",
        ):
            with self.subTest(message=message):
                self.assertEqual(ai_service._classify_pending_reply(message), "confirm")

    def test_natural_rejections(self):
        for message in (
            "No",
            "No thanks",
            "Cancel that",
            "Don't do it",
            "No, don't do it.",
            "Not anymore",
            "Leave it",
            "Never mind",
        ):
            with self.subTest(message=message):
                self.assertEqual(ai_service._classify_pending_reply(message), "reject")

    def test_chatter_and_questions_clarify_without_executing(self):
        for message in (
            "Yes, I like portfolios",
            "It's a no from me",
            "What time did you set?",
            "Friday",
            "yes but only the website one",
            "no way, tell me more",
            "Hmm",
        ):
            with self.subTest(message=message):
                self.assertEqual(ai_service._classify_pending_reply(message), "clarify")

    def test_corrections_new_actions_and_unrelated_topics(self):
        self.assertEqual(
            ai_service._classify_pending_reply("Move it to Friday at 5pm"), "correct"
        )
        self.assertEqual(
            ai_service._classify_pending_reply("Yes, move it to Friday"), "correct"
        )
        self.assertEqual(
            ai_service._classify_pending_reply("Create it for Friday"), "correct"
        )
        self.assertEqual(
            ai_service._classify_pending_reply("Remind me at 5 instead"), "correct"
        )
        self.assertEqual(
            ai_service._classify_pending_reply("Set the time to 2 pm"), "correct"
        )
        self.assertEqual(
            ai_service._classify_pending_reply("Set the date to Friday"), "correct"
        )
        self.assertEqual(
            ai_service._classify_pending_reply("Push the deadline to Monday"),
            "correct",
        )
        self.assertEqual(
            ai_service._classify_pending_reply("What time did you set?"), "clarify"
        )
        self.assertEqual(
            ai_service._classify_pending_reply("Add a task to call mum"), "new_action"
        )
        self.assertEqual(
            ai_service._classify_pending_reply("What should I do today?"), "unrelated"
        )
        self.assertEqual(
            ai_service._classify_pending_reply("How was my day?"), "unrelated"
        )
        self.assertEqual(ai_service._classify_pending_reply("Thanks!"), "unrelated")


class PendingFirstChatTests(unittest.IsolatedAsyncioTestCase):
    def _chat_harness(self, db, turns, confirm=None, reject=None, coaching=None):
        conversation = SimpleNamespace(
            id=uuid.uuid4(), updated_at=datetime.now(timezone.utc)
        )
        patches = [
            patch.object(
                ai_service, "continue_conversation",
                new=AsyncMock(return_value=conversation),
            ),
            patch.object(
                ai_service, "load_recent_turns", new=AsyncMock(return_value=turns)
            ),
        ]
        if coaching is None:
            patches.append(
                patch.object(
                    ai_service, "assemble_coaching_context",
                    new=AsyncMock(
                        side_effect=AssertionError("must not reach Gemini")
                    ),
                )
            )
        else:
            patches.append(
                patch.object(
                    ai_service, "assemble_coaching_context",
                    new=AsyncMock(return_value=coaching),
                )
            )
        if confirm is not None:
            patches.append(
                patch.object(
                    action_service, "confirm_pending_action", new=confirm
                )
            )
        if reject is not None:
            patches.append(
                patch.object(action_service, "reject_pending_action", new=reject)
            )
        return conversation, patches

    async def test_natural_confirmations_execute_without_gemini(self):
        for message in (
            "Yes please", "I confirm", "Looks good", "Go ahead with that",
            "Create it", "Please proceed",
        ):
            with self.subTest(message=message):
                pending_id = uuid.uuid4()
                user = SimpleNamespace(id=uuid.uuid4())
                db = FakeSession([_pending_row(pending_id)])
                latest = SimpleNamespace(pending_action_id=pending_id)
                confirm = AsyncMock(return_value={"status": "created"})
                conversation, patches = self._chat_harness(
                    db, [latest], confirm=confirm
                )
                for entered in patches:
                    entered.start()
                try:
                    result = await ai_service.handle_chat(
                        db, user, message, conversation_id=conversation.id
                    )
                finally:
                    for entered in patches:
                        entered.stop()
                confirm.assert_awaited_once_with(db, user, pending_id, commit=False)
                self.assertEqual(result.resolved_action_status, "created")

    async def test_natural_rejections_execute_without_gemini(self):
        for message in (
            "No thanks", "Cancel that", "Don't do it", "Not anymore", "Leave it",
        ):
            with self.subTest(message=message):
                pending_id = uuid.uuid4()
                user = SimpleNamespace(id=uuid.uuid4())
                db = FakeSession([_pending_row(pending_id)])
                latest = SimpleNamespace(pending_action_id=pending_id)
                reject = AsyncMock(return_value={"status": "rejected"})
                conversation, patches = self._chat_harness(db, [latest], reject=reject)
                for entered in patches:
                    entered.start()
                try:
                    result = await ai_service.handle_chat(
                        db, user, message, conversation_id=conversation.id
                    )
                finally:
                    for entered in patches:
                        entered.stop()
                reject.assert_awaited_once_with(db, user, pending_id, commit=False)
                self.assertEqual(result.resolved_action_status, "rejected")

    async def test_chatter_clarifies_and_keeps_proposal(self):
        pending_id = uuid.uuid4()
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession([_pending_row(pending_id)])
        latest = SimpleNamespace(pending_action_id=pending_id)
        confirm = AsyncMock(return_value={"status": "created"})
        reject = AsyncMock(return_value={"status": "rejected"})
        conversation, patches = self._chat_harness(
            db, [latest], confirm=confirm, reject=reject
        )
        for entered in patches:
            entered.start()
        try:
            result = await ai_service.handle_chat(
                db, user, "Yes, I like portfolios",
                conversation_id=conversation.id,
            )
        finally:
            for entered in patches:
                entered.stop()
        confirm.assert_not_awaited()
        reject.assert_not_awaited()
        self.assertIn("haven't changed anything yet", result.message)
        self.assertIsNone(result.pending_action_id)

    async def test_unrelated_message_coaches_without_confirming(self):
        pending_id = uuid.uuid4()
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession([_pending_row(pending_id)])
        latest = SimpleNamespace(pending_action_id=pending_id)
        confirm = AsyncMock(return_value={"status": "created"})
        reject = AsyncMock(return_value={"status": "rejected"})
        conversation, patches = self._chat_harness(
            db, [latest], confirm=confirm, reject=reject,
            coaching=_coaching(),
        )
        for entered in patches:
            entered.start()
        try:
            with patch.object(
                ai_service.gemini, "generate_chat_response_with_tools",
                return_value={"text": "Here is your plan.", "tool_call": None},
            ):
                result = await ai_service.handle_chat(
                    db, user, "What should I do today?",
                    conversation_id=conversation.id,
                )
        finally:
            for entered in patches:
                entered.stop()
        confirm.assert_not_awaited()
        reject.assert_not_awaited()
        self.assertEqual(result.message, "Here is your plan.")

    async def test_correction_supersedes_only_after_restaging(self):
        pending_id = uuid.uuid4()
        old = _pending_row(pending_id)
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession()
        # Reads in order: open proposals, AI-processing access, the
        # correction-merge row fetch (scripted empty, so the correction
        # stages fresh), duplicate proposal check (finds nothing, so the
        # correction stages), then the supersede-reject of the old row.
        db.execute = AsyncMock(side_effect=[
            FakeResult([old]),
            FakeResult(None),
            FakeResult(None),
            FakeResult(None),
            FakeResult(old),
        ])
        db.add = Mock(
            side_effect=lambda obj: setattr(obj, "id", obj.id or uuid.uuid4())
        )
        latest = SimpleNamespace(pending_action_id=pending_id)
        coaching = _coaching(
            plan=SimpleNamespace(action_intent=True),
            allow_tools=True,
            allowed_tool_names=frozenset({"update_task"}),
            action_request_message="Move it to Friday at 5pm",
            require_confirmation=True,
        )
        conversation, patches = self._chat_harness(db, [latest], coaching=coaching)
        for entered in patches:
            entered.start()
        try:
            with patch.object(
                ai_service.gemini, "generate_chat_response_with_tools",
                return_value={
                    "text": None,
                    "tool_call": {
                        "name": "create_task",
                        "args": {
                            "title": "go to bed",
                            "due_date": "2030-01-04T17:00:00",
                        },
                    },
                },
            ):
                result = await ai_service.handle_chat(
                    db, user, "Move it to Friday at 5pm",
                    conversation_id=conversation.id,
                )
        finally:
            for entered in patches:
                entered.stop()
        # The pending create operation stayed eligible despite the
        # update-leaning wording, and the old proposal was superseded.
        # Supersedes record a distinct status: the user never declined
        # the old proposal, so it must never render rejection wording.
        self.assertIsNotNone(result.pending_action_id)
        self.assertEqual(result.pending_action_kind, "create_task")
        self.assertEqual(old.status, "superseded")
        self.assertEqual(old.outcome, {"status": "superseded", "superseded": True})
        self.assertEqual(result.resolved_action_status, "rejected")
        self.assertEqual(
            result.resolved_action_id,
            action_service.opaque_action_reference(user.id, pending_id),
        )

    async def test_yes_with_no_proposal_and_fabricating_model(self):
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession()
        conversation, patches = self._chat_harness(db, [], coaching=_coaching())
        for entered in patches:
            entered.start()
        try:
            with patch.object(
                ai_service.gemini, "generate_chat_response_with_tools",
                return_value={
                    "text": "My capabilities change from time to time.",
                    "tool_call": None,
                },
            ):
                result = await ai_service.handle_chat(
                    db, user, "Yes", conversation_id=uuid.uuid4()
                )
        finally:
            for entered in patches:
                entered.stop()
        self.assertNotIn("capabilities change", result.message)
        self.assertIn("waiting for confirmation", result.message)


class LonePendingFallbackTests(unittest.IsolatedAsyncioTestCase):
    """P0.6: one unexpired proposal stays confirmable without turn linkage."""

    def _chat_harness(self, db, turns, confirm=None, coaching=None):
        conversation = SimpleNamespace(
            id=uuid.uuid4(), updated_at=datetime.now(timezone.utc)
        )
        patches = [
            patch.object(
                ai_service, "continue_conversation",
                new=AsyncMock(return_value=conversation),
            ),
            patch.object(
                ai_service, "load_recent_turns", new=AsyncMock(return_value=turns)
            ),
        ]
        if coaching is None:
            patches.append(
                patch.object(
                    ai_service, "assemble_coaching_context",
                    new=AsyncMock(
                        side_effect=AssertionError("must not reach Gemini")
                    ),
                )
            )
        else:
            patches.append(
                patch.object(
                    ai_service, "assemble_coaching_context",
                    new=AsyncMock(return_value=coaching),
                )
            )
        if confirm is not None:
            patches.append(
                patch.object(
                    action_service, "confirm_pending_action", new=confirm
                )
            )
        return conversation, patches

    async def test_yes_executes_lone_proposal_without_turn_linkage(self):
        pending_id = uuid.uuid4()
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession([_pending_row(pending_id)])
        confirm = AsyncMock(return_value={"status": "created"})
        conversation, patches = self._chat_harness(db, [], confirm=confirm)
        for entered in patches:
            entered.start()
        try:
            result = await ai_service.handle_chat(
                db, user, "Yes", conversation_id=conversation.id
            )
        finally:
            for entered in patches:
                entered.stop()
        confirm.assert_awaited_once_with(db, user, pending_id, commit=False)
        self.assertEqual(result.resolved_action_status, "created")

    async def test_two_open_proposals_never_fall_back(self):
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession([_pending_row(uuid.uuid4()), _pending_row(uuid.uuid4())])
        confirm = AsyncMock(return_value={"status": "created"})
        conversation, patches = self._chat_harness(
            db, [], confirm=confirm, coaching=_coaching()
        )
        for entered in patches:
            entered.start()
        try:
            with patch.object(
                ai_service.gemini, "generate_chat_response_with_tools",
                return_value={"text": "Which one did you mean?", "tool_call": None},
            ):
                result = await ai_service.handle_chat(
                    db, user, "Yes", conversation_id=conversation.id
                )
        finally:
            for entered in patches:
                entered.stop()
        confirm.assert_not_awaited()
        self.assertEqual(result.message, "Which one did you mean?")

    async def test_stale_flag_survives_when_no_lone_proposal_exists(self):
        pending_id = uuid.uuid4()
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession([])
        latest = SimpleNamespace(pending_action_id=pending_id)
        conversation, patches = self._chat_harness(db, [latest])
        for entered in patches:
            entered.start()
        try:
            result = await ai_service.handle_chat(
                db, user, "Yes", conversation_id=conversation.id
            )
        finally:
            for entered in patches:
                entered.stop()
        self.assertIn("no longer waiting", result.message)


class HonestyGuardTests(unittest.TestCase):
    def test_tool_availability_excuses_are_replaced(self):
        for text in (
            "I don't have task creation tools.",
            "My capabilities change from time to time.",
            "I cannot create tasks directly.",
            "Task tools are unavailable right now.",
            "I'm unable to access your tasks at the moment.",
        ):
            with self.subTest(text=text):
                filtered = ai_service._safe_model_response(
                    text, action_requested=False, tool_called=False,
                    tools_offered=False,
                )
                self.assertIn("waiting for confirmation", filtered)
                self.assertNotIn("capabilit", filtered.lower().replace(
                    "waiting for confirmation", ""))

    def test_honest_coaching_passes_through(self):
        for text in (
            "You don't have any tasks due today.",
            "I can help you plan your tasks.",
            "I'll let you know once you've built the habit — keep going.",
            "Finishing one small step today would be real progress.",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    ai_service._safe_model_response(
                        text, action_requested=False, tool_called=False,
                        tools_offered=False,
                    ),
                    text,
                )

    def test_prose_only_offers_are_replaced(self):
        for text in (
            "I will create a task for midnight.",
            "Let me add that to your list.",
            "I can set up a reminder for 11:30 PM.",
            "I'll schedule the deadline for Friday.",
        ):
            with self.subTest(text=text):
                filtered = ai_service._safe_model_response(
                    text, action_requested=True, tool_called=False,
                )
                self.assertIn("haven't changed anything yet", filtered)

    def test_benign_coaching_is_not_an_offer(self):
        for text in (
            "I can make it easier by breaking it down.",
            "I'll help you break it down.",
            "I will update you tomorrow.",
            "Let me know how it goes.",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    ai_service._safe_model_response(
                        text, action_requested=True, tool_called=False,
                    ),
                    text,
                )


class BedtimeSchedulingTests(unittest.IsolatedAsyncioTestCase):
    async def test_clocks_attribute_to_deadline_and_reminder(self):
        mentions = tool_executor._clock_mentions(
            "Create a task to go to bed at midnight. Remind me at 11:30 PM."
        )
        self.assertEqual(mentions, [(0, 0, False), (23, 30, True)])

    async def test_bedtime_deadline_plus_earlier_reminder(self):
        message = (
            "Create a task to go to bed at midnight on December 15. "
            "Remind me at 11:30 PM."
        )
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {
                "title": "go to bed",
                "due_date": "2026-12-15T00:00:00",
                "reminder_time": "2026-12-14T23:30:00",
            },
            request_message=message,
            now=datetime(2026, 12, 14, 20, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(normalized["due_date"], "2026-12-14T23:00:00+00:00")
        self.assertEqual(normalized["reminder_time"], "2026-12-14T22:30:00+00:00")
        self.assertFalse(normalized["due_date_is_all_day"])
        self.assertIn("12:00 AM", summary)
        self.assertIn("11:30 PM", summary)

    async def test_midnight_is_start_of_day_not_end(self):
        normalized, _ = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {"title": "go to bed", "due_date": "2026-12-15T00:00:00"},
            request_message="Create a task for midnight on December 15.",
            now=datetime(2026, 12, 14, 20, 0, tzinfo=timezone.utc),
        )
        # 00:00 WAT on the 15th is 23:00 UTC on the 14th — never 23:59.
        self.assertEqual(normalized["due_date"], "2026-12-14T23:00:00+00:00")

    async def test_midnight_rejects_date_only_deadline(self):
        with self.assertRaisesRegex(ValueError, "preserve the time"):
            await tool_executor.validate_confirmation_tool(
                FakeSession(),
                _user(),
                "create_task",
                {"title": "go to bed", "due_date": "2026-12-15"},
                request_message="Create a task for midnight on December 15.",
                now=datetime(2026, 12, 14, 20, 0, tzinfo=timezone.utc),
            )


class ExplicitReminderTests(unittest.IsolatedAsyncioTestCase):
    """Explicit reminder times are never shifted, however worded."""

    async def test_reminder_buried_in_sentence_is_not_shifted(self):
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {
                "title": "call mum",
                "due_date": "2026-12-23T14:00:00",
                "reminder_time": "2026-12-23T14:00:00",
            },
            request_message="Remind me to call mum tomorrow at 2pm.",
            now=datetime(2026, 12, 22, 6, 56, tzinfo=timezone.utc),
        )
        # 2 PM WAT is 13:00 UTC — kept exactly, with no 30-minute note.
        self.assertEqual(normalized["reminder_time"], "2026-12-23T13:00:00+00:00")
        self.assertNotIn("30 minutes before", summary)
        self.assertIn("2:00 PM", summary)

    async def test_plain_task_keeps_default_reminder(self):
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {"title": "call mum", "due_date": "2026-12-23T14:00:00"},
            request_message="Create a task to call mum tomorrow at 2 PM.",
            now=datetime(2026, 12, 22, 6, 56, tzinfo=timezone.utc),
        )
        self.assertEqual(normalized["reminder_time"], "2026-12-23T12:30:00+00:00")
        self.assertIn("30 minutes before", summary)

    async def test_echoed_reminder_without_request_is_still_defaulted(self):
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {
                "title": "call mum",
                "due_date": "2026-12-23T14:00:00",
                "reminder_time": "2026-12-23T14:00:00",
            },
            request_message="Create a task to call mum tomorrow at 2 PM.",
            now=datetime(2026, 12, 22, 6, 56, tzinfo=timezone.utc),
        )
        self.assertEqual(normalized["reminder_time"], "2026-12-23T12:30:00+00:00")
        self.assertIn("30 minutes before", summary)

    async def test_dateless_midnight_asks_for_the_date(self):
        with self.assertRaisesRegex(ValueError, "calendar date"):
            await tool_executor.validate_confirmation_tool(
                FakeSession(),
                _user(),
                "create_task",
                {"title": "go to bed", "due_date": "2026-12-15T00:00:00"},
                request_message="Create a task to go to bed at midnight.",
                now=datetime(2026, 12, 14, 20, 0, tzinfo=timezone.utc),
            )

    async def test_task_name_containing_midnight_is_not_a_time(self):
        normalized, _ = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {"title": "midnight oil", "due_date": "2026-12-14"},
            request_message="Add midnight oil for December 14, 2026",
            now=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        )
        self.assertTrue(normalized["due_date_is_all_day"])

    async def test_reminder_must_match_its_own_time(self):
        with self.assertRaisesRegex(ValueError, "reminder does not match"):
            await tool_executor.validate_confirmation_tool(
                FakeSession(),
                _user(),
                "create_task",
                {
                    "title": "go to bed",
                    "due_date": "2026-12-15T00:00:00",
                    "reminder_time": "2026-12-14T22:00:00",
                },
                request_message=(
                    "Create a task to go to bed at midnight on December 15. "
                    "Remind me at 11:30 PM."
                ),
                now=datetime(2026, 12, 14, 20, 0, tzinfo=timezone.utc),
            )

    async def test_reminder_later_than_deadline_still_rejected(self):
        with self.assertRaisesRegex(ValueError, "cannot be after the deadline"):
            await tool_executor.validate_confirmation_tool(
                FakeSession(),
                _user(),
                "create_task",
                {
                    "title": "call",
                    "due_date": "2026-12-13T16:00:00",
                    "reminder_time": "2026-12-13T17:00:00",
                },
                request_message="Add a call for December 13, 2026 at 4 PM.",
                now=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
            )


class ReminderDeclineTests(unittest.IsolatedAsyncioTestCase):
    async def test_decline_variants_leave_no_reminder(self):
        base = "Add a task to read for December 13, 2026 at 4 PM"
        for message in (
            f"{base}, no reminder",
            f"{base}, no reminders",
            "Add a task to read for December 13, 2026 at 4 PM. "
            "I don't want a reminder.",
            "Add a task to read for December 13, 2026 at 4 PM. "
            "I do not need a reminder.",
            f"{base}; turn off reminders",
            f"{base}; no need for a reminder",
            f"{base}, without a reminder",
            f"{base}. Don't remind me.",
            "Add a task to read for December 13, 2026 at 4 PM. "
            "I don\u2019t want a reminder.",
        ):
            with self.subTest(message=message):
                normalized, summary = await tool_executor.validate_confirmation_tool(
                    FakeSession(),
                    _user(),
                    "create_task",
                    {"title": "read", "due_date": "2026-12-13T16:00:00"},
                    request_message=message,
                    now=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
                )
                self.assertNotIn("reminder_time", normalized)
                self.assertIn("no reminder, as requested", summary)

    async def test_thirty_minute_default_preserved(self):
        normalized, summary = await tool_executor.validate_confirmation_tool(
            FakeSession(),
            _user(),
            "create_task",
            {"title": "read", "due_date": "2026-12-13T16:00:00"},
            request_message="Add a task to read for December 13, 2026 at 4 PM",
            now=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(normalized["reminder_time"], "2026-12-13T14:30:00+00:00")
        self.assertIn("30 minutes before the deadline", summary)


if __name__ == "__main__":
    unittest.main()
