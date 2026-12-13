import json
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

from app.ai import gemini  # noqa: E402
from app.ai.context_budget import MAX_OUTPUT_TOKENS  # noqa: E402
from app.ai.errors import InvalidModelResponse  # noqa: E402
from app.ai.context_service import (  # noqa: E402
    _is_after_summary_cursor,
    _is_covered_by_summary,
    _has_uncovered_history,
)
from app.ai.service import get_conversation  # noqa: E402
from app.memory.service import search_by_vector  # noqa: E402


class FakeResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value

    def scalars(self):
        return self

    def all(self):
        return self.value


class FakeSession:
    def __init__(self, results):
        self.execute = AsyncMock(side_effect=[FakeResult(result) for result in results])


def interaction(index, created_at=None):
    return SimpleNamespace(
        id=uuid.UUID(int=index),
        created_at=created_at
        or datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(hours=index),
        question=f"Question {index}",
        response=f"Response {index}",
        intent="general_coaching",
        pending_action_id=None,
        resolved_action_id=None,
        resolved_action_status=None,
    )


class ConversationPaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_history_pages_are_chronological_and_cursor_is_oldest_returned_turn(self):
        owner_id = uuid.uuid4()
        conversation_id = uuid.uuid4()
        conversation = SimpleNamespace(
            id=conversation_id,
            user_id=owner_id,
            title="Coaching",
            updated_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        )
        first_page_db = FakeSession(
            [conversation, [interaction(3), interaction(2), interaction(1)]]
        )

        first_page = await get_conversation(
            first_page_db, owner_id, conversation_id, limit=2
        )

        self.assertEqual(
            [turn.id for turn in first_page.messages],
            [uuid.UUID(int=2), uuid.UUID(int=3)],
        )
        self.assertTrue(first_page.has_more)
        self.assertEqual(first_page.next_cursor, uuid.UUID(int=2))

        cursor = interaction(2)
        second_page_db = FakeSession([conversation, cursor, [interaction(1)]])
        second_page = await get_conversation(
            second_page_db,
            owner_id,
            conversation_id,
            limit=2,
            before_interaction_id=cursor.id,
        )

        self.assertEqual(
            [turn.id for turn in second_page.messages],
            [uuid.UUID(int=1)],
        )
        self.assertFalse(second_page.has_more)
        self.assertIsNone(second_page.next_cursor)

    async def test_cursor_from_another_chat_is_not_accepted(self):
        owner_id = uuid.uuid4()
        conversation_id = uuid.uuid4()
        conversation = SimpleNamespace(id=conversation_id, user_id=owner_id)
        db = FakeSession([conversation, None])

        result = await get_conversation(
            db,
            owner_id,
            conversation_id,
            before_interaction_id=uuid.uuid4(),
        )

        self.assertIsNone(result)
        self.assertEqual(db.execute.await_count, 2)

    def test_summary_cursor_distinguishes_covered_from_unsummarized_turns(self):
        cursor_time = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
        cursor_id = uuid.UUID(int=20)
        covered = interaction(19, cursor_time)
        cursor = interaction(20, cursor_time)
        newer = interaction(21, cursor_time)

        self.assertTrue(_is_covered_by_summary(covered, cursor_id, cursor_time))
        self.assertFalse(_is_after_summary_cursor(covered, cursor_id, cursor_time))
        self.assertFalse(_is_covered_by_summary(newer, cursor_id, cursor_time))
        self.assertTrue(_is_after_summary_cursor(newer, cursor_id, cursor_time))
        self.assertTrue(_is_covered_by_summary(cursor, cursor_id, cursor_time))

    def test_uncovered_history_is_detected_beyond_the_recent_window(self):
        turns = [interaction(index) for index in range(1, 66)]
        cursor_time = turns[0].created_at

        self.assertTrue(_has_uncovered_history(turns, None, None))
        self.assertFalse(
            _has_uncovered_history(turns, turns[0].id, cursor_time)
        )
        self.assertFalse(
            _has_uncovered_history(turns[1:], turns[0].id, cursor_time)
        )


class GeminiPromptTests(unittest.TestCase):
    def test_chat_usage_is_returned_and_output_budget_is_explicit(self):
        response = SimpleNamespace(
            text="A concise response.",
            function_calls=[],
            usage_metadata=SimpleNamespace(
                prompt_token_count=123,
                candidates_token_count=17,
            ),
        )
        chat = SimpleNamespace(send_message=Mock(return_value=response))
        client = SimpleNamespace(
            chats=SimpleNamespace(create=Mock(return_value=chat))
        )
        with patch.object(gemini, "get_client", return_value=client), patch.dict(
            os.environ, {"GEMINI_MODEL": "gemini-3.5-flash-lite"}
        ):
            result = gemini.generate_chat_response_with_tools(
                "system", [], "synthetic question", allow_tools=False
            )

        config = client.chats.create.call_args.kwargs["config"]
        self.assertEqual(config.max_output_tokens, MAX_OUTPUT_TOKENS)
        self.assertEqual(result["input_tokens"], 123)
        self.assertEqual(result["output_tokens"], 17)
        self.assertGreater(result["estimated_input_tokens"], 0)

    def test_summary_rejects_source_ids_not_present_in_input(self):
        response = SimpleNamespace(
            text=json.dumps(
                {
                    "claims": [
                        {
                            "text": "The user chose a weekly planning routine.",
                            "stance": "user_statement",
                            "evidence": "I want a weekly routine.",
                            "source_interaction_ids": [str(uuid.uuid4())],
                        }
                    ]
                }
            )
        )
        client = SimpleNamespace(
            models=SimpleNamespace(generate_content=Mock(return_value=response))
        )
        with patch.object(gemini, "get_client", return_value=client), patch.dict(
            os.environ, {"GEMINI_MODEL": "gemini-3.5-flash-lite"}
        ):
            with self.assertRaises(InvalidModelResponse):
                gemini.generate_conversation_summary(
                    [],
                    [
                        {
                            "id": str(uuid.uuid4()),
                            "question": "Synthetic question",
                            "response": "Synthetic answer",
                        }
                    ],
                )

    def test_summary_accepts_exactly_cited_source_evidence(self):
        source_id = str(uuid.uuid4())
        response = SimpleNamespace(
            text=json.dumps(
                {
                    "claims": [
                        {
                            "text": "The user wants a weekly planning routine.",
                            "stance": "user_statement",
                            "evidence": "I want a weekly routine.",
                            "source_interaction_ids": [source_id],
                        }
                    ]
                }
            )
        )
        client = SimpleNamespace(
            models=SimpleNamespace(generate_content=Mock(return_value=response))
        )
        with patch.object(gemini, "get_client", return_value=client), patch.dict(
            os.environ, {"GEMINI_MODEL": "gemini-3.5-flash-lite"}
        ):
            claims = gemini.generate_conversation_summary(
                [],
                [
                    {
                        "id": source_id,
                        "question": "I want a weekly routine.",
                        "response": "We can plan for that.",
                    }
                ],
            )

        self.assertEqual(claims[0]["source_interaction_ids"], [source_id])


class SameConversationMemoryIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_long_term_search_excludes_current_conversation_only(self):
        user_id = uuid.uuid4()
        conversation_id = uuid.uuid4()
        result = SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: []))
        db = SimpleNamespace(execute=AsyncMock(return_value=result))

        await search_by_vector(
            db,
            user_id=user_id,
            vector=[0.1, 0.2],
            exclude_conversation_id=conversation_id,
        )

        statement, parameters = db.execute.await_args.args
        self.assertIn("ai_interactions", str(statement))
        self.assertEqual(parameters["exclude_conversation_id"], conversation_id)
        self.assertEqual(parameters["user_id"], user_id)


if __name__ == "__main__":
    unittest.main()
