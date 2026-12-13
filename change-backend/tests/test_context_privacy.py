import os
import unittest
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from app.ai.task_context import load_open_tasks, load_task_facts  # noqa: E402
from app.memory import policy, retrieval  # noqa: E402
from app.memory.policy import MemoryAccess  # noqa: E402

USER = uuid.uuid4()
NOW = datetime(2026, 10, 15, 6, 30, tzinfo=timezone.utc)


class CapturingDB:
    """Records every statement so tests can check user scoping without a database."""

    def __init__(self):
        self.statements = []
        self.nested = None
        self.rowcount = 0

        class Result:
            def scalars(self_inner):
                return self_inner

            def all(self_inner):
                return []

            def scalar_one_or_none(self_inner):
                return None

            rowcount = 3

        self._result = Result

    async def execute(self, statement, params=None):
        self.statements.append((statement, params))
        return self._result()

    def begin_nested(self):
        class Ctx:
            async def __aenter__(self_inner):
                return None

            async def __aexit__(self_inner, *a):
                return False

        return Ctx()

    async def commit(self):
        pass


def bound_values(statement):
    try:
        return list(statement.compile().params.values())
    except Exception:
        return []


class RetrievalPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_memory_off_blocks_before_any_embedding_or_search(self):
        with patch.object(retrieval, "lock_memory_access", AsyncMock(return_value=MemoryAccess(False, "memory_off"))), \
             patch.object(retrieval, "embed_texts", AsyncMock()) as embed, \
             patch.object(retrieval, "search_by_vector", AsyncMock()) as search:
            result = await retrieval.retrieve_memories(
                CapturingDB(), user_id=USER, question="what did I write last week?", intent="recall", needed=True
            )
        self.assertEqual(result.state, "blocked")
        self.assertFalse(result.memories)
        embed.assert_not_awaited()
        search.assert_not_awaited()
        self.assertIn("turned off", retrieval.memory_prompt_section(result))

    async def test_ai_disabled_account_is_blocked_too(self):
        with patch.object(retrieval, "lock_memory_access", AsyncMock(return_value=MemoryAccess(False, "ai_disabled"))):
            result = await retrieval.retrieve_memories(
                CapturingDB(), user_id=USER, question="remember when I said", intent="recall", needed=True
            )
        self.assertEqual(result.state, "blocked")

    async def test_search_is_scoped_to_the_authenticated_user_and_excludes_history(self):
        search = AsyncMock(return_value=[
            {"similarity": 0.9, "source_id": "in-history", "source_type": "conversation_user",
             "content": "already in this chat", "source_created_at": NOW},
            {"similarity": 0.85, "source_id": "other", "source_type": "brain_dump",
             "content": "older entry", "source_created_at": NOW},
        ])
        with patch.object(retrieval, "lock_memory_access", AsyncMock(return_value=MemoryAccess(True, "ok"))), \
             patch.object(retrieval, "embed_texts", AsyncMock(return_value=[[0.0] * 3])), \
             patch.object(retrieval, "search_by_vector", search):
            result = await retrieval.retrieve_memories(
                CapturingDB(), user_id=USER, question="what did I say about my goals", intent="recall",
                needed=True, exclude_source_ids=["in-history"],
            )
        self.assertEqual(search.await_args.kwargs["user_id"], USER)
        self.assertEqual([m.source_id for m in result.memories], ["other"])


class TaskScopingTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_task_query_is_filtered_by_user(self):
        db = CapturingDB()
        await load_task_facts(db, USER, need_tasks=True, need_events=True, timezone_name="Africa/Lagos", now=NOW)
        await load_open_tasks(db, USER)
        self.assertGreaterEqual(len(db.statements), 5)
        for statement, _ in db.statements:
            self.assertIn(USER, bound_values(statement), str(statement)[:120])


class OptOutTests(unittest.IsolatedAsyncioTestCase):
    async def test_turning_memory_off_deletes_only_derived_chunks(self):
        db = CapturingDB()
        result = await policy.set_personal_memory(db, USER, False)
        sql = " ".join(str(statement) for statement, _ in db.statements).lower()
        self.assertIn("delete from memory_chunks", sql)
        for original in ("brain_dumps", "check_ins", "ai_interactions", "tasks"):
            self.assertNotIn(f"delete from {original}", sql)
        self.assertFalse(result["enabled"])

    async def test_turning_memory_on_purges_nothing(self):
        db = CapturingDB()
        await policy.set_personal_memory(db, USER, True)
        self.assertNotIn("delete from", " ".join(str(s) for s, _ in db.statements).lower())

    async def test_ai_permission_and_memory_consent_are_separate(self):
        class PermissionDB:
            def __init__(self, row):
                self.row = row

            async def execute(self, *_args, **_kwargs):
                return SimpleNamespace(first=lambda: self.row)

        ai_allowed = await policy.ai_processing_allowed(PermissionDB((True, True)), USER)
        consent_off = await policy.ai_processing_allowed(PermissionDB((False, True)), USER)
        memory_denied = await policy.memory_access(PermissionDB((False, True, True)), USER)
        missing_memory_consent = await policy.memory_access(
            PermissionDB((None, True, True)), USER
        )
        memory_ok_consent_off = await policy.memory_access(
            PermissionDB((True, True, False)), USER
        )
        ai_disabled = await policy.ai_processing_allowed(PermissionDB((True, False)), USER)
        missing_user = await policy.ai_processing_allowed(PermissionDB(None), USER)

        self.assertTrue(ai_allowed.allowed)
        self.assertEqual(ai_allowed.reason, "ok")
        self.assertFalse(consent_off.allowed)
        self.assertEqual(consent_off.reason, "consent_off")
        self.assertFalse(memory_denied.allowed)
        self.assertEqual(memory_denied.reason, "memory_off")
        self.assertFalse(missing_memory_consent.allowed)
        self.assertFalse(memory_ok_consent_off.allowed)
        self.assertEqual(memory_ok_consent_off.reason, "consent_off")
        self.assertFalse(ai_disabled.allowed)
        self.assertEqual(ai_disabled.reason, "ai_disabled")
        self.assertFalse(missing_user.allowed)
        self.assertEqual(missing_user.reason, "no_user")


class CombinedAccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_combined_access_matches_the_separate_decisions(self):
        class CountingDB:
            def __init__(self, row):
                self.row = row
                self.calls = 0

            async def execute(self, *_args, **_kwargs):
                self.calls += 1
                return SimpleNamespace(first=lambda: self.row)

        rows = [
            (True, True, True),
            (False, True, True),
            (True, False, True),
            (True, True, False),
            (None, True, True),
            (True, None, True),
            None,
        ]
        for row in rows:
            db = CountingDB(row)
            memory, ai = await policy.combined_access(db, USER)
            expected_memory = await policy.memory_access(CountingDB(row), USER)
            ai_row = None if row is None else (row[2], row[1])
            expected_ai = await policy.ai_processing_allowed(CountingDB(ai_row), USER)
            self.assertEqual(
                (memory.allowed, memory.reason),
                (expected_memory.allowed, expected_memory.reason),
                f"memory mismatch for row {row}",
            )
            self.assertEqual(
                (ai.allowed, ai.reason),
                (expected_ai.allowed, expected_ai.reason),
                f"ai mismatch for row {row}",
            )
            self.assertEqual(db.calls, 1, f"expected one lookup for row {row}")


if __name__ == "__main__":
    unittest.main()
