import os
import unittest
from unittest.mock import patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://127.0.0.1:5432/change_app_test",
)
os.environ.setdefault("GEMINI_MODEL", "gemini-test-model")

from google.genai import types  # noqa: E402

from app.ai import gemini  # noqa: E402


class _FakeChatResponse:
    def __init__(self, text="hello"):
        self.text = text
        self.function_calls = []


class _FakeChat:
    def __init__(self):
        self.sent = []

    def send_message(self, message):
        # Mirror the installed SDK: Content objects are rejected, while
        # str, Part, and lists of parts are accepted.
        if isinstance(message, types.Content):
            raise ValueError("Message must be a valid part type")
        self.sent.append(message)
        return _FakeChatResponse()


class _FakeChats:
    def __init__(self, chat):
        self._chat = chat

    def create(self, **kwargs):
        return self._chat


class _FakeClient:
    def __init__(self, chat):
        self.chats = _FakeChats(chat)


class ChatMessageShapeTests(unittest.TestCase):
    def _run_chat(self, **kwargs):
        chat = _FakeChat()
        with patch.object(gemini, "get_client", return_value=_FakeClient(chat)):
            result = gemini.generate_chat_response_with_tools(
                "system", [], "hi", **kwargs
            )
        return chat, result

    def test_context_payload_sends_parts_not_content(self):
        chat, result = self._run_chat(context_payload="untrusted rows")
        self.assertEqual(result["tool_call"], None)
        self.assertEqual(len(chat.sent), 1)
        message = chat.sent[0]
        self.assertIsInstance(message, list)
        self.assertTrue(all(isinstance(part, types.Part) for part in message))
        joined = " ".join(part.text or "" for part in message)
        self.assertIn("hi", joined)
        self.assertIn("untrusted rows", joined)

    def test_plain_message_stays_plain_text(self):
        chat, result = self._run_chat()
        self.assertEqual(result["text"], "hello")
        self.assertEqual(chat.sent, ["hi"])

    def test_tool_result_sends_parts_not_content(self):
        chat = _FakeChat()
        text = gemini.send_tool_result(chat, "create_task", {"ok": True})
        self.assertEqual(text, "hello")
        self.assertEqual(len(chat.sent), 1)
        message = chat.sent[0]
        self.assertIsInstance(message, list)
        self.assertEqual(len(message), 1)
        self.assertIsInstance(message[0], types.Part)
        self.assertIsNotNone(message[0].function_response)


class ChatTimeoutBudgetTests(unittest.TestCase):
    def test_generation_budget_stays_within_client_timeout(self):
        # The client aborts at CHAT_REQUEST_TIMEOUT_MS (75s); the server
        # generation budget plus context assembly must fit inside it, or
        # the client kills turns the server would have completed.
        self.assertLessEqual(gemini.GEMINI_REQUEST_TIMEOUT_MS, 60_000)


if __name__ == "__main__":
    unittest.main()
