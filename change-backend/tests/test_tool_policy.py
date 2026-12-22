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

from app.ai import action_service  # noqa: E402
from app.ai.intent_router import plan_sources  # noqa: E402
from app.ai.tool_policy import decide_tools  # noqa: E402
from app.memory.retrieval import MEMORY_RULES, RetrievalResult, RetrievedMemory  # noqa: E402

T0 = datetime(2026, 10, 1, tzinfo=timezone.utc)
FOUND = RetrievalResult(
    "found", [RetrievedMemory("brain_dump", "a", "entry", T0, 0.8)], mode="vector"
)
NONE = RetrievalResult("none_found", mode="vector")


class _EmptyResult:
    def scalar_one_or_none(self):
        return None


class FakeSession:
    def __init__(self):
        # No open proposals: the duplicate-staging check finds nothing.
        self.execute = AsyncMock(return_value=_EmptyResult())
        self.add = Mock()
        self.flush = AsyncMock()
        self.commit = AsyncMock()
        self.rollback = AsyncMock()


class DecisionTests(unittest.TestCase):
    def test_no_action_intent_means_no_tools_even_without_memory(self):
        d = decide_tools(plan_sources("What should I do today?"), NONE)
        self.assertFalse(d.offer_tools)

    def test_action_without_memory_is_offered_immediately(self):
        d = decide_tools(plan_sources("Add a task to call mum tomorrow"), RetrievalResult("not_needed"))
        self.assertTrue(d.offer_tools)
        self.assertFalse(d.require_confirmation)

    def test_memory_does_not_block_a_legitimate_action_but_forces_confirmation(self):
        plan = plan_sources("Remind me to send the portfolio, like I mentioned last week")
        d = decide_tools(plan, FOUND, action_message="Remind me to send the portfolio")
        self.assertTrue(plan.need_memory and plan.action_intent)
        self.assertTrue(d.offer_tools)
        self.assertTrue(d.require_confirmation)

    def test_memory_alone_never_enables_tools(self):
        d = decide_tools(plan_sources("Do you remember what I told you about my goals?"), FOUND)
        self.assertFalse(d.offer_tools)

    def test_out_of_scope_gets_no_tools(self):
        self.assertFalse(decide_tools(plan_sources("write me a python script"), NONE).offer_tools)

    def test_task_context_does_not_revoke_tools_and_requires_confirmation(self):
        d = decide_tools(
            plan_sources("Reschedule Sing barry"),
            NONE,
            action_message="Reschedule Sing barry",
            untrusted_context=True,
        )
        self.assertTrue(d.offer_tools)
        self.assertTrue(d.require_confirmation)
        self.assertEqual(d.allowed_tool_names, frozenset({"update_task"}))

    def test_action_only_exposes_matching_operation(self):
        d = decide_tools(
            plan_sources("Reschedule Sing barry"),
            NONE,
            action_message="Reschedule Sing barry",
        )
        self.assertEqual(d.allowed_tool_names, frozenset({"update_task"}))

    def test_priority_phrasings_expose_update_task(self):
        for message in (
            "Make it high priority.",
            "Bump this to high priority.",
            "Set this task to high priority.",
            "Change its priority to low.",
            "Mark the gym task medium priority.",
            "Make this a high priority task",
        ):
            with self.subTest(message=message):
                plan = plan_sources(message)
                self.assertTrue(plan.action_intent, message)
                d = decide_tools(plan, NONE, action_message=message)
                self.assertTrue(d.offer_tools, message)
                self.assertEqual(
                    d.allowed_tool_names, frozenset({"update_task"}), message
                )

    def test_priority_list_creation_still_routes_to_create(self):
        for message in (
            "make my priority list",
            "Create a weekend priority list",
        ):
            with self.subTest(message=message):
                plan = plan_sources(message)
                self.assertTrue(plan.action_intent, message)
                d = decide_tools(plan, NONE, action_message=message)
                self.assertEqual(
                    d.allowed_tool_names, frozenset({"create_task"}), message
                )

    def test_prompt_wording(self):
        self.assertNotIn("cannot create or change tasks", MEMORY_RULES)
        self.assertIn("current message", MEMORY_RULES)


class ForcedConfirmationTests(unittest.IsolatedAsyncioTestCase):
    async def test_forced_create_is_staged_not_executed(self):
        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone="Africa/Lagos")
        db = FakeSession()
        with patch.object(action_service, "execute_tool", new=AsyncMock()) as execute:
            result = await action_service.handle_tool_call(
                db, user, uuid.uuid4(), "create_task",
                {"title": "Send portfolio", "due_date": "2026-10-30"},
                eligible=True,
                force_confirmation=True,
            )
        self.assertEqual(result["status"], "awaiting_confirmation")
        self.assertIn("Send portfolio", result["summary"])
        execute.assert_not_awaited()
        pending = db.add.call_args.args[0]
        self.assertEqual(pending.tool_name, "create_task")
        self.assertEqual(pending.arguments["title"], "Send portfolio")

    async def test_unforced_create_still_auto_executes(self):
        user = SimpleNamespace(id=uuid.uuid4())
        db = FakeSession()
        with patch.object(
            action_service, "execute_tool",
            new=AsyncMock(return_value={"status": "created", "task_id": "x"}),
        ) as execute:
            result = await action_service.handle_tool_call(
                db, user, uuid.uuid4(), "create_task", {"title": "Call mum"},
                eligible=True,
            )
        self.assertEqual(result["status"], "created")
        execute.assert_awaited_once()

    async def test_forced_create_still_validates_arguments(self):
        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone="Africa/Lagos")
        db = FakeSession()
        result = await action_service.handle_tool_call(
            db, user, uuid.uuid4(), "create_task", {"title": "  "},
            eligible=True, force_confirmation=True
        )
        self.assertEqual(result["status"], "error")
        db.add.assert_not_called()
        result = await action_service.handle_tool_call(
            db, user, uuid.uuid4(), "create_task",
            {"title": "ok", "task_id": "injected"}, eligible=True, force_confirmation=True,
        )
        self.assertEqual(result["status"], "error")

    async def test_unknown_tool_is_rejected_even_when_forced(self):
        user = SimpleNamespace(id=uuid.uuid4())
        result = await action_service.handle_tool_call(
            FakeSession(), user, uuid.uuid4(), "complete_task", {}, force_confirmation=True
        )
        self.assertEqual(result["status"], "error")


if __name__ == "__main__":
    unittest.main()


class NoToolsHonestyTests(unittest.TestCase):
    def test_more_natural_action_phrasings_are_recognised(self):
        from app.ai.intent_router import is_action_request

        for message in ("put it on my list for Friday", "don't let me forget the rent", "note that down"):
            self.assertTrue(is_action_request(message), message)

    def test_want_and_need_phrasings_are_recognised(self):
        from app.ai.intent_router import is_action_request

        for message in (
            "I want to move my dentist task to Friday",
            "I need to reschedule the gym session",
            "I want to read on C Sharp tomorrow at 4 PM",
            "I need to read on C Sharp for December 13, 2026 at 4 PM",
            "We need to cancel the gym task",
            "I'd like to add a task for tomorrow",
            "Lets move the portfolio review to Friday",
            "Let's add a reminder to call mum",
        ):
            self.assertTrue(is_action_request(message), message)
        for message in (
            "I want to be more consistent",
            "I need to understand my patterns",
            "I want to feel less stressed",
            "I need more time",
            "I moved house last year",
        ):
            self.assertFalse(is_action_request(message), message)

    def test_note_forbids_claiming_a_task_change(self):
        from app.ai.service import sanitize_assistant_response

        self.assertNotIn(
            "Tool note:",
            sanitize_assistant_response("Tool note: no task tools are available this turn."),
        )

    def test_empty_model_responses_get_a_safe_fallback(self):
        from app.ai.service import _safe_model_response, sanitize_assistant_response

        for empty in (None, "", "   "):
            with self.subTest(empty=empty):
                fallback = sanitize_assistant_response(empty)
                self.assertTrue(fallback.strip())
                self.assertIn("What would you like to do", fallback)
                self.assertEqual(
                    _safe_model_response(empty, action_requested=True), fallback
                )
                self.assertEqual(
                    _safe_model_response(empty, action_requested=False), fallback
                )

    def test_model_cannot_claim_task_success_without_execution(self):
        from app.ai.service import _safe_model_response

        response = _safe_model_response("I moved Sing barry to 6 pm.", action_requested=True)
        self.assertNotIn("moved Sing barry", response)

    def test_passive_success_claims_are_caught_in_every_word_order(self):
        from app.ai.service import _safe_model_response

        for text in (
            "Your task has been added.",
            "Your task was created.",
            "The task has been rescheduled.",
            "This task is now completed.",
            "That task was updated.",
            "Your tasks have been moved to Friday.",
            "It has been cancelled.",
        ):
            with self.subTest(text=text):
                response = _safe_model_response(text, action_requested=True)
                self.assertIn("haven't changed anything yet", response)

    def test_task_status_prose_without_completion_verbs_passes_through(self):
        from app.ai.service import _safe_model_response

        for text in (
            "Your tasks for today are listed above.",
            "That task is still open.",
            "Your task list looks manageable.",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    _safe_model_response(text, action_requested=False), text
                )

    def test_model_cannot_fabricate_in_flight_execution_on_action_turns(self):
        from app.ai.service import _safe_model_response

        for text in (
            "I've sent the request to update your portfolio task deadline to Friday. "
            "Once the update completes, I'll let you know.",
            "I have submitted the change and I'll let you know when it is done.",
            "Your request was sent and is being processed.",
        ):
            response = _safe_model_response(text, action_requested=True)
            self.assertIn("haven't changed anything yet", response)

    def test_progress_words_pass_through_on_non_action_turns(self):
        from app.ai.service import _safe_model_response

        text = "I'll let you know once you've built the habit — keep going."
        self.assertEqual(
            _safe_model_response(text, action_requested=False), text
        )

    def test_proposal_ritual_without_a_tool_call_is_replaced(self):
        from app.ai.service import _safe_model_response

        text = (
            "I haven't changed anything yet. Update 'Portfolio site': "
            "set its priority to high. Please confirm or reject it below, "
            "or reply Yes or No."
        )
        response = _safe_model_response(
            text, action_requested=True, tool_called=False
        )
        self.assertIn("haven't changed anything yet", response)
        self.assertNotIn("reply Yes or No", response)

    def test_proposal_ritual_passes_through_when_a_tool_was_called(self):
        from app.ai.service import _safe_model_response

        text = "I staged that — please confirm or reject it below."
        self.assertEqual(
            _safe_model_response(text, action_requested=True, tool_called=True),
            text,
        )

    def test_leaked_tool_call_json_is_replaced(self):
        from app.ai.service import _safe_model_response

        text = (
            '```json\n{"name": "update_task", '
            '"arguments": {"task_name": "portfolio website"}}\n```'
        )
        for action_requested in (True, False):
            response = _safe_model_response(text, action_requested=action_requested)
            self.assertNotIn("update_task", response)

    def test_ordinary_prose_is_not_tool_call_json(self):
        from app.ai.service import _safe_model_response

        text = "I walked this morning and feel better about the day."
        self.assertEqual(_safe_model_response(text, action_requested=False), text)

    def test_bare_and_fenced_payloads_are_replaced(self):
        from app.ai.service import _safe_model_response

        payload = '{"title": "read on C Sharp", "due_date": "2026-12-13T16:00:00"}'
        for text in (
            payload,
            "Proposed task:\n```json\n" + payload + "\n```",
            "```\n" + payload + "\n```",
        ):
            for action_requested in (True, False):
                response = _safe_model_response(text, action_requested=action_requested)
                self.assertNotIn("read on C Sharp", response)
                self.assertNotIn("{", response)

    def test_text_form_calls_and_payload_prose_are_replaced(self):
        from app.ai.service import _safe_model_response

        for text in (
            'I will call update_task({"task_name": "Finish website", "due_date": "2026-12-13"}) for you.',
            "update_task payload: title=Finish website, due_date=2026-12-13. Confirm?",
            "Calling create_task now.",
        ):
            for action_requested in (True, False):
                response = _safe_model_response(text, action_requested=action_requested)
                self.assertNotIn("update_task", response)
                self.assertNotIn("create_task", response)

    def test_malformed_payload_json_is_replaced(self):
        from app.ai.service import _safe_model_response

        for text in (
            '```json\n{"task_name": "Finish website",\n```',
            '{"task_name": "Finish website", "due_date": ',
        ):
            response = _safe_model_response(text, action_requested=True)
            self.assertIn("haven't changed anything yet", response)

    def test_extract_text_action_shapes(self):
        from app.ai.service import _extract_text_action

        bare = '{"title": "read on C Sharp", "due_date": "2026-12-13T16:00:00"}'
        self.assertEqual(
            _extract_text_action(bare),
            ("create_task", {"title": "read on C Sharp", "due_date": "2026-12-13T16:00:00"}),
        )
        self.assertEqual(
            _extract_text_action("Here:\n```json\n" + bare + "\n```"),
            ("create_task", {"title": "read on C Sharp", "due_date": "2026-12-13T16:00:00"}),
        )
        named = (
            '{"name": "update_task", "arguments": '
            '{"task_name": "Finish website", "due_date": "2026-12-13"}}'
        )
        self.assertEqual(
            _extract_text_action("I will call update_task(" + named + ") for you."),
            ("update_task", {"task_name": "Finish website", "due_date": "2026-12-13"}),
        )
        # Multiple, ambiguous, listing, malformed, and foreign shapes: no recovery.
        self.assertIsNone(_extract_text_action(bare + "\n" + bare))
        self.assertIsNone(_extract_text_action('[{"title": "Buy milk"}]'))
        self.assertIsNone(_extract_text_action('```json\n{"task_name": "X",\n```'))
        self.assertIsNone(_extract_text_action('{"foo": 1}'))
        self.assertIsNone(_extract_text_action("No braces here."))
        self.assertIsNone(_extract_text_action(""))
