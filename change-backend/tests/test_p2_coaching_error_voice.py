"""Sections 5-7: coaching accuracy, error transparency, voice reliability.

Companion to test_p0_chat_reliability.py and test_p1_reliability_remediation.py.
Uses mocked AI responses and deterministic fixtures; no live calls.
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
from app.ai.prompt_builder import SYSTEM_PROMPT, build_system_prompt  # noqa: E402
from app.ai.tool_executor import (  # noqa: E402
    ActionValidationError,
    _parse_due_date,
    _parse_reminder_time,
)


class FakeResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class FakeSession:
    def __init__(self, result=None):
        self.execute = AsyncMock(return_value=FakeResult(result))
        self.rollback = AsyncMock()
        self.commit = AsyncMock()
        self.flush = AsyncMock()


def _user():
    return SimpleNamespace(id=uuid.uuid4(), last_active_timezone="Africa/Lagos")


def _pending_row(tool_name="update_task", arguments=None):
    return SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        conversation_id=uuid.uuid4(),
        tool_name=tool_name,
        summary="Update reading?",
        arguments=arguments or {"task_id": str(uuid.uuid4())},
        status="pending",
        outcome=None,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
    )


class ErrorCopyTests(unittest.TestCase):
    """Remediation §6: every code renders safe, specific copy."""

    def test_each_code_renders_its_message(self):
        expectations = {
            "invalid_deadline": "pin down that deadline",
            "invalid_reminder": "pin down that reminder time",
            "reminder_after_deadline": "after the deadline",
            "ambiguous_datetime": "which date and time you mean",
            "missing_detail": "What date and time, priority, or reminder",
            "not_permitted": "couldn't find that task",
            "invalid_request": "couldn't make sense",
            "select_task": "Reply with the number",
            "backend_unavailable": "wrong on my side",
        }
        for code, snippet in expectations.items():
            with self.subTest(code=code):
                value = ai_service._action_response({"status": "error", "error_code": code})
                self.assertIn(snippet, value)

    def test_only_retryable_codes_invite_a_retry(self):
        for code in ("select_task", "backend_unavailable"):
            with self.subTest(code=code):
                value = ai_service._action_response({"status": "error", "error_code": code})
                self.assertIn("Please try again", value)
        for code in (
            "invalid_deadline",
            "invalid_reminder",
            "reminder_after_deadline",
            "ambiguous_datetime",
            "missing_detail",
            "not_permitted",
            "invalid_request",
        ):
            with self.subTest(code=code):
                value = ai_service._action_response({"status": "error", "error_code": code})
                self.assertNotIn("Please try again", value)

    def test_explicit_retryable_flag_wins_over_code_default(self):
        value = ai_service._action_response(
            {"status": "error", "error_code": "invalid_deadline", "retryable": True}
        )
        self.assertIn("Please try again", value)
        value = ai_service._action_response(
            {"status": "error", "error_code": "backend_unavailable", "retryable": False}
        )
        self.assertNotIn("Please try again", value)

    def test_unknown_code_falls_back_to_generic_copy(self):
        value = ai_service._action_response(
            {"status": "error", "error_code": "future_code", "reason": "postgres password=secret"}
        )
        self.assertIn("couldn't safely", value)
        self.assertNotIn("secret", value)

    def test_internal_reason_never_reaches_chat_text(self):
        value = ai_service._action_response(
            {
                "status": "error",
                "error_code": "invalid_request",
                "reason": "Model supplied a task_id that isn't a valid UUID",
            }
        )
        self.assertNotIn("Model supplied", value)
        self.assertNotIn("task_id", value)


class ValidationCodeTests(unittest.IsolatedAsyncioTestCase):
    """Remediation §6: validators attach stable codes, not just text."""

    def test_bad_deadline_carries_invalid_deadline(self):
        with self.assertRaises(ActionValidationError) as raised:
            _parse_due_date("not-a-date", _user())
        self.assertEqual(raised.exception.code, "invalid_deadline")

    def test_reminder_after_deadline_carries_its_code(self):
        due = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        with self.assertRaises(ActionValidationError) as raised:
            _parse_reminder_time("2026-12-16T10:00:00", _user(), due)
        self.assertEqual(raised.exception.code, "reminder_after_deadline")

    def test_date_only_reminder_carries_invalid_reminder(self):
        with self.assertRaises(ActionValidationError) as raised:
            _parse_reminder_time("2026-12-15", _user())
        self.assertEqual(raised.exception.code, "invalid_reminder")

    def test_codes_are_still_plain_value_errors(self):
        # Existing ValueError handling keeps working.
        self.assertTrue(issubclass(ActionValidationError, ValueError))

    async def test_ineligible_tool_reports_not_permitted(self):
        outcome = await action_service.handle_tool_call(
            FakeSession(),
            _user(),
            uuid.uuid4(),
            "delete_task",
            {"task_name": "x"},
            eligible=False,
        )
        self.assertEqual(outcome["status"], "error")
        self.assertEqual(outcome["error_code"], "not_permitted")

    async def test_update_without_fields_reports_missing_detail(self):
        outcome = await action_service.handle_tool_call(
            FakeSession(),
            _user(),
            uuid.uuid4(),
            "update_task",
            {"task_name": "reading"},
            eligible=True,
        )
        self.assertEqual(outcome["status"], "error")
        self.assertEqual(outcome["error_code"], "missing_detail")

    async def test_direct_create_with_bad_deadline_reports_invalid_deadline(self):
        outcome = await action_service.handle_tool_call(
            FakeSession(),
            _user(),
            uuid.uuid4(),
            "create_task",
            {"title": "bed", "due_date": "not-a-date"},
            eligible=True,
        )
        self.assertEqual(outcome["status"], "error")
        self.assertEqual(outcome["error_code"], "invalid_deadline")


class ConfirmationErrorTests(unittest.IsolatedAsyncioTestCase):
    """Remediation §6: confirmation preserves codes; both paths agree."""

    async def test_confirmation_preserves_nested_error_code(self):
        pending = _pending_row()
        db = FakeSession(pending)
        nested = {
            "status": "error",
            "error_code": "invalid_deadline",
            "reason": "due_date must be an ISO 8601 date or date-time",
        }
        with patch.object(
            action_service, "execute_tool", new=AsyncMock(return_value=nested)
        ):
            outcome = await action_service.confirm_pending_action(
                db, _user(), pending.id, commit=False
            )
        self.assertEqual(outcome["status"], "error")
        self.assertEqual(outcome["error_code"], "invalid_deadline")
        self.assertEqual(
            outcome["reason"], "due_date must be an ISO 8601 date or date-time"
        )

    async def test_confirmation_error_without_code_maps_to_backend(self):
        pending = _pending_row()
        db = FakeSession(pending)
        with patch.object(
            action_service,
            "execute_tool",
            new=AsyncMock(return_value={"status": "error"}),
        ):
            outcome = await action_service.confirm_pending_action(
                db, _user(), pending.id, commit=False
            )
        self.assertEqual(outcome["error_code"], "backend_unavailable")

    async def test_direct_and_confirmation_paths_render_identically(self):
        direct = ai_service._action_response(
            {"status": "error", "error_code": "reminder_after_deadline"}
        )
        pending = _pending_row()
        db = FakeSession(pending)
        with patch.object(
            action_service,
            "execute_tool",
            new=AsyncMock(
                return_value={
                    "status": "error",
                    "error_code": "reminder_after_deadline",
                    "reason": "reminder_time cannot be after the deadline",
                }
            ),
        ):
            confirmed = await action_service.confirm_pending_action(
                db, _user(), pending.id, commit=False
            )
        self.assertEqual(direct, ai_service._action_response(confirmed))

    async def test_confirming_a_selection_points_at_the_numbered_choice(self):
        pending = _pending_row(
            tool_name=action_service.SELECT_TASK_TOOL, arguments={"candidates": []}
        )
        db = FakeSession(pending)
        outcome = await action_service.confirm_pending_action(
            db, _user(), pending.id, commit=False
        )
        self.assertEqual(outcome["error_code"], "select_task")
        self.assertIn(
            "Reply with the number", ai_service._action_response(outcome)
        )


class CoachingPromptTests(unittest.TestCase):
    """Remediation §5: grounding rules ship in the system prompt."""

    def test_unsupported_completion_counts_ruled_out(self):
        self.assertIn("cite the exact number and window", SYSTEM_PROMPT)
        self.assertIn(
            "say what is actually visible instead of claiming progress",
            SYSTEM_PROMPT,
        )

    def test_grounded_praise_ruled(self):
        self.assertIn("Praise only what the evidence supports", SYSTEM_PROMPT)
        self.assertIn(
            "without presenting them as independently verified", SYSTEM_PROMPT
        )

    def test_single_completion_is_not_a_pattern(self):
        self.assertIn("One event is not a recurring pattern", SYSTEM_PROMPT)
        self.assertIn(
            'never a pattern such as "consistent" or "productive"', SYSTEM_PROMPT
        )

    def test_fact_memory_inference_labeled(self):
        self.assertIn("Label the source of every claim", SYSTEM_PROMPT)
        self.assertIn(
            "Never present an inference as a retrieved memory or a verified fact",
            SYSTEM_PROMPT,
        )

    def test_grounding_rules_reach_the_built_prompt(self):
        prompt = build_system_prompt("coaching", "some context", "2026-12-20")
        for snippet in (
            "cite the exact number and window",
            "Praise only what the evidence supports",
            "Label the source of every claim",
        ):
            self.assertIn(snippet, prompt)

    def test_warmth_preserved(self):
        self.assertIn("warm, specific, non-judgmental", SYSTEM_PROMPT)
        self.assertIn("Do not shame missed or postponed tasks", SYSTEM_PROMPT)
