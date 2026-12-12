"""Regression tests for parallel AI read stages.

Branches must run concurrently on separate stamped sessions, preserve the
sequential failure semantics, and always close their sessions on success,
failure, or cancellation. No database is touched: the session factory is
a fake, and only the orchestration plus the real stamping helper run.
"""

import asyncio
import os
import unittest
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from app.ai import context_service  # noqa: E402
from app.ai.behavior import BehaviorFacts  # noqa: E402
from app.db_context import clear_db_context  # noqa: E402
from app.ai.progress_context import ProgressFacts  # noqa: E402
from app.ai.task_context import TaskFacts  # noqa: E402
from app.memory.retrieval import RetrievalResult  # noqa: E402

USER = uuid.uuid4()


@asynccontextmanager
async def _instant_branch_session(user_id):
    yield SimpleNamespace()


class FakeBranchSession:
    """Recording stand-in for a branch session (async CM protocol only)."""

    def __init__(self, events, tag):
        self.events = events
        self.tag = tag
        self.closed = False

    async def execute(self, statement, params=None):
        self.events.append((self.tag, "execute", str(statement)[:40]))
        return SimpleNamespace()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        self.closed = True
        self.events.append((self.tag, "close", ""))
        return False


class FakeSessionMaker:
    def __init__(self, events, sessions):
        self.events = events
        self.sessions = sessions

    def __call__(self):
        session = FakeBranchSession(self.events, f"session-{len(self.sessions)}")
        self.sessions.append(session)
        return session


class BranchRunnerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clear_db_context()

    def tearDown(self):
        clear_db_context()

    async def test_branches_run_concurrently_not_sequentially(self):
        entered_a = asyncio.Event()
        entered_b = asyncio.Event()

        async def loader_a(db):
            entered_a.set()
            await asyncio.wait_for(entered_b.wait(), timeout=5)
            return "a"

        async def loader_b(db):
            entered_b.set()
            await asyncio.wait_for(entered_a.wait(), timeout=5)
            return "b"

        with patch.object(
            context_service, "_branch_session", new=_instant_branch_session
        ):
            result = await context_service._gather_branches(
                USER, [("a", loader_a, (), {}), ("b", loader_b, (), {})]
            )
        self.assertEqual(result, {"a": "a", "b": "b"})

    async def test_each_branch_gets_its_own_stamped_session_first(self):
        events = []
        sessions = []
        seen = {}

        async def loader(db, name):
            seen[name] = db
            events.append((db.tag, "loader-ran", ""))
            return name

        with patch.object(
            context_service, "AsyncSessionLocal",
            new=FakeSessionMaker(events, sessions),
        ):
            result = await context_service._gather_branches(
                USER,
                [("x", loader, ("x",), {}), ("y", loader, ("y",), {})],
            )
        self.assertEqual(result, {"x": "x", "y": "y"})
        # Separate sessions, both stamped before their loader ran, both closed.
        self.assertEqual(len(sessions), 2)
        self.assertIsNot(seen["x"], seen["y"])
        self.assertTrue(all(session.closed for session in sessions))
        for session in sessions:
            kinds = [kind for tag, kind, *_ in events if tag == session.tag]
            self.assertEqual(kinds, ["execute", "loader-ran", "close"])
            stamp = next(
                text for tag, kind, text in events if tag == session.tag
            )
            self.assertIn("set_config", stamp)

    async def test_first_error_in_job_order_is_reraised_and_sessions_close(self):
        events = []
        sessions = []

        async def ok_loader(db):
            events.append("ok-ran")
            return "ok"

        async def bad_loader(db):
            raise RuntimeError("boom")

        with patch.object(
            context_service, "AsyncSessionLocal",
            new=FakeSessionMaker(events, sessions),
        ):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                await context_service._gather_branches(
                    USER,
                    [("ok", ok_loader, (), {}), ("bad", bad_loader, (), {})],
                )
        self.assertIn("ok-ran", events)
        self.assertEqual(len(sessions), 2)
        self.assertTrue(all(session.closed for session in sessions))

    async def test_cancellation_still_closes_branch_sessions(self):
        events = []
        sessions = []
        started = asyncio.Event()

        async def slow_loader(db):
            started.set()
            await asyncio.sleep(30)
            return "never"

        with patch.object(
            context_service, "AsyncSessionLocal",
            new=FakeSessionMaker(events, sessions),
        ):
            task = asyncio.ensure_future(
                context_service._gather_branches(
                    USER, [("slow", slow_loader, (), {})]
                )
            )
            await asyncio.wait_for(started.wait(), timeout=5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(len(sessions), 1)
        self.assertTrue(sessions[0].closed)

    async def test_turns_loader_failure_degrades_to_empty_history(self):
        with patch.object(
            context_service, "load_recent_turns",
            new=AsyncMock(side_effect=RuntimeError("down")),
        ):
            turns = await context_service._load_turns_lenient(
                SimpleNamespace(), USER, uuid.uuid4()
            )
        self.assertEqual(turns, [])


class WaveMappingTests(unittest.IsolatedAsyncioTestCase):
    def _patch_loaders(self):
        patches = [
            patch.object(
                context_service, "_branch_session", new=_instant_branch_session
            ),
            patch.object(
                context_service, "load_open_tasks", new=AsyncMock(return_value=[])
            ),
            patch.object(
                context_service, "resolve_user_timezone",
                new=AsyncMock(return_value=ZoneInfo("Africa/Lagos")),
            ),
            patch.object(
                context_service, "compute_data_freshness",
                new=AsyncMock(
                    return_value=SimpleNamespace(to_prompt_line=lambda: "")
                ),
            ),
            patch.object(
                context_service, "load_recent_turns", new=AsyncMock(return_value=[])
            ),
            patch.object(
                context_service, "load_task_facts",
                new=AsyncMock(return_value=TaskFacts("not_needed", "")),
            ),
            patch.object(
                context_service, "load_task_history_facts",
                new=AsyncMock(return_value=TaskFacts("not_needed", "")),
            ),
            patch.object(
                context_service, "load_behavior_observations",
                new=AsyncMock(return_value=BehaviorFacts("not_needed", "")),
            ),
            patch.object(
                context_service, "load_checkin_facts",
                new=AsyncMock(return_value=SimpleNamespace(state="x", prompt="")),
            ),
            patch.object(
                context_service, "retrieve_memories",
                new=AsyncMock(return_value=RetrievalResult("not_needed")),
            ),
            patch.object(
                context_service, "load_progress_facts",
                new=AsyncMock(return_value=ProgressFacts("not_needed")),
            ),
        ]
        entered = [item.start() for item in patches]
        self.addCleanup(lambda: [item.stop() for item in patches])
        return entered

    async def test_task_message_runs_task_branch_exactly_once(self):
        mocks = self._patch_loaders()
        (
            _, open_tasks, _, freshness, recent_turns, task_facts,
            task_history, behavior, checkins, memories, progress,
        ) = mocks
        coaching = await context_service.assemble_coaching_context(
            SimpleNamespace(),
            user_id=USER,
            message="Add a meeting with Ana tomorrow",
            conversation_id=uuid.uuid4(),
            preloaded_turns=[],
        )
        open_tasks.assert_awaited_once()
        freshness.assert_awaited_once()
        recent_turns.assert_not_awaited()
        task_facts.assert_awaited_once()
        task_history.assert_not_awaited()
        behavior.assert_not_awaited()
        checkins.assert_not_awaited()
        memories.assert_not_awaited()
        progress.assert_not_awaited()
        self.assertEqual(
            task_facts.await_args.kwargs["prefetched_open"], []
        )
        self.assertEqual(coaching.plan.action_intent, True)

    async def test_recall_message_runs_memory_branch_exactly_once(self):
        mocks = self._patch_loaders()
        (
            _, open_tasks, _, freshness, recent_turns, task_facts,
            task_history, behavior, checkins, memories, progress,
        ) = mocks
        coaching = await context_service.assemble_coaching_context(
            SimpleNamespace(),
            user_id=USER,
            message="What did I say about my goals?",
            conversation_id=uuid.uuid4(),
            preloaded_turns=[],
        )
        open_tasks.assert_awaited_once()
        freshness.assert_awaited_once()
        task_facts.assert_not_awaited()
        memories.assert_awaited_once()
        self.assertEqual(
            memories.await_args.kwargs["exclude_source_ids"], []
        )

    async def test_out_of_scope_starts_no_task_branch(self):
        mocks = self._patch_loaders()
        (
            _, open_tasks, _, freshness, recent_turns, task_facts,
            task_history, behavior, checkins, memories, progress,
        ) = mocks
        await context_service.assemble_coaching_context(
            SimpleNamespace(),
            user_id=USER,
            message="Write me a poem about homework",
            conversation_id=uuid.uuid4(),
            preloaded_turns=[],
        )
        open_tasks.assert_not_awaited()
        task_facts.assert_not_awaited()
        memories.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
