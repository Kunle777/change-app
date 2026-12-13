"""Gemini client lifecycle across event loops (Celery asyncio.run safety).

Each Celery task runs in its own asyncio.run() loop, which is closed when
the task ends. The Gemini SDK caches its async HTTP transport on the
client, so reusing one process-global client across loops reuses dead
transports and raises "Event loop is closed". These tests pin the
loop-aware lifecycle: one client per loop, reuse within a loop, and
cleanup of the stale client. No network access; the SDK is mocked.
"""
import asyncio
import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://127.0.0.1:5432/change_app_test",
)

from app.ai import gemini  # noqa: E402


def _run(coro_fn, *args):
    """One fresh event loop per call, exactly like a Celery task body."""

    async def main():
        return await coro_fn(*args)

    return asyncio.run(main())


class GeminiClientLifecycleTests(unittest.TestCase):
    def setUp(self):
        self._saved = (
            gemini._client,
            gemini._client_loop,
            gemini._tts_http_client,
            gemini._tts_http_client_loop,
        )
        gemini._client = None
        gemini._client_loop = None
        gemini._tts_http_client = None
        gemini._tts_http_client_loop = None

    def tearDown(self):
        (
            gemini._client,
            gemini._client_loop,
            gemini._tts_http_client,
            gemini._tts_http_client_loop,
        ) = self._saved

    def test_same_loop_reuses_one_client(self):
        created = []

        async def use_twice():
            first = gemini.get_client()
            second = gemini.get_client()
            return first, second

        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch.object(
            gemini.genai, "Client", side_effect=lambda **kwargs: created.append(Mock())
            or created[-1]
        ):
            first, second = _run(use_twice)

        self.assertIs(first, second)
        self.assertEqual(len(created), 1)

    def test_sequential_loops_never_share_a_client(self):
        created = []

        async def use_once():
            return gemini.get_client()

        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch.object(
            gemini.genai, "Client", side_effect=lambda **kwargs: created.append(Mock())
            or created[-1]
        ):
            first_loop_client = _run(use_once)
            second_loop_client = _run(use_once)

        self.assertEqual(len(created), 2)
        self.assertIsNot(first_loop_client, second_loop_client)
        first_loop_client.close.assert_called_once_with()
        second_loop_client.close.assert_not_called()

    def test_sync_caller_shares_cached_client_without_rebuild(self):
        created = []
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch.object(
            gemini.genai, "Client", side_effect=lambda **kwargs: created.append(Mock())
            or created[-1]
        ):
            # No running loop: sync transport is not loop-bound.
            first = gemini.get_client()
            second = gemini.get_client()

        self.assertIs(first, second)
        self.assertEqual(len(created), 1)

    def test_tts_client_is_loop_aware(self):
        async def use_once():
            return gemini._tts_client()

        first = _run(use_once)
        second = _run(use_once)
        self.assertIsNot(first, second)

        async def use_twice():
            return gemini._tts_client(), gemini._tts_client()

        same_a, same_b = _run(use_twice)
        self.assertIs(same_a, same_b)

    def test_close_tts_client_resets_loop_binding(self):
        async def use_close_reuse():
            before = gemini._tts_client()
            await gemini.close_tts_http_client()
            after = gemini._tts_client()
            return before, after

        before, after = _run(use_close_reuse)
        self.assertIsNot(before, after)

    def test_stale_close_failure_does_not_block_rebuild(self):
        broken = Mock()
        broken.close.side_effect = RuntimeError("already gone")
        created = [broken]
        gemini._client = broken
        gemini._client_loop = Mock(name="dead-loop")

        async def use_once():
            return gemini.get_client()

        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch.object(
            gemini.genai, "Client", side_effect=lambda **kwargs: created.append(Mock())
            or created[-1]
        ):
            fresh = _run(use_once)

        self.assertIsNot(fresh, broken)
        broken.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
