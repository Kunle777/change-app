"""MVP isolation tests: cross-user access attempts via existing mock patterns.

No live database required. Statement-capture tests pin the user_id filter
in generated queries; reference tests execute the real opaque-reference
logic; JWT tests execute the real decoder.
"""
import os
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

import jwt as pyjwt  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from app.ai import action_service  # noqa: E402
from app.ai import service as ai_service  # noqa: E402
from app.braindump import service as dump_service  # noqa: E402
from app.checkins import service as checkin_service  # noqa: E402
from app.memory import service as memory_service  # noqa: E402
from app.tasks import references as task_refs  # noqa: E402
from app.tasks import service as task_service  # noqa: E402
from app.users.dependencies import get_current_user  # noqa: E402
from app.users.security import decode_supabase_token  # noqa: E402


def _session_with(result):
    return SimpleNamespace(
        execute=AsyncMock(return_value=result),
        add=Mock(),
        flush=AsyncMock(),
        refresh=AsyncMock(),
        commit=AsyncMock(),
        rollback=AsyncMock(),
        delete=AsyncMock(),
    )


def _empty_result():
    return SimpleNamespace(
        scalar_one_or_none=Mock(return_value=None),
        scalars=Mock(return_value=SimpleNamespace(all=Mock(return_value=[]))),
        first=Mock(return_value=None),
        mappings=Mock(return_value=SimpleNamespace(all=Mock(return_value=[]))),
    )


class StatementScopingTests(unittest.IsolatedAsyncioTestCase):
    async def test_task_lookup_filters_by_caller(self):
        db = _session_with(_empty_result())
        caller, task_id = uuid.uuid4(), uuid.uuid4()

        found = await task_service.get_task_by_id(db, task_id, caller)

        self.assertIsNone(found)
        statement = str(db.execute.call_args.args[0])
        self.assertIn("tasks.user_id", statement)
        self.assertIn("tasks.id", statement)

    async def test_locked_task_lookup_preserves_owner_filter(self):
        from sqlalchemy.dialects import postgresql

        db = _session_with(_empty_result())
        caller, task_id = uuid.uuid4(), uuid.uuid4()

        await task_service.get_task_by_id(
            db, task_id, caller, for_update=True
        )

        statement = str(
            db.execute.call_args.args[0].compile(
                dialect=postgresql.dialect()
            )
        )
        self.assertIn("tasks.user_id", statement)
        self.assertIn("tasks.id", statement)
        self.assertIn("FOR UPDATE", statement)

    async def test_task_mutations_funnel_through_scoped_lookup(self):
        # update/delete/complete/snooze all resolve via get_task_by_id, so a
        # foreign id resolves to None before any write can happen.
        db = _session_with(_empty_result())
        update = SimpleNamespace(model_dump=Mock(return_value={"title": "x"}))

        self.assertIsNone(
            await task_service.update_task(db, uuid.uuid4(), update, uuid.uuid4()))
        self.assertIsNone(
            await task_service.delete_task(db, uuid.uuid4(), uuid.uuid4()))
        self.assertIsNone(
            await task_service.mark_task_completed(db, uuid.uuid4(), uuid.uuid4()))
        self.assertIsNone(
            await task_service.snooze_task(db, uuid.uuid4(), uuid.uuid4()))
        self.assertFalse(db.commit.await_count)

    async def test_braindump_access_filters_by_caller(self):
        db = _session_with(_empty_result())

        self.assertIsNone(
            await dump_service.get_brain_dump_by_id(db, uuid.uuid4(), uuid.uuid4()))
        statement = str(db.execute.call_args.args[0])
        self.assertIn("brain_dumps.user_id", statement)

    async def test_braindump_delete_requires_ownership(self):
        db = _session_with(_empty_result())

        self.assertIsNone(
            await dump_service.delete_brain_dump(db, uuid.uuid4(), uuid.uuid4()))
        self.assertFalse(db.commit.await_count)

    async def test_checkin_lookup_filters_by_caller(self):
        db = _session_with(_empty_result())

        self.assertIsNone(
            await checkin_service.get_checkin_by_id(db, uuid.uuid4(), uuid.uuid4()))
        statement = str(db.execute.call_args.args[0])
        self.assertIn("checkins.user_id", statement)

    async def test_conversation_detail_filters_by_caller(self):
        db = _session_with(_empty_result())

        detail = await ai_service.get_conversation(
            db, uuid.uuid4(), uuid.uuid4())

        self.assertIsNone(detail)
        statement = str(db.execute.call_args.args[0])
        self.assertIn("ai_conversations.user_id", statement)

    async def test_memory_vector_search_filters_by_caller_and_model(self):
        db = _session_with(_empty_result())
        caller = uuid.uuid4()

        hits = await memory_service.search_by_vector(
            db, user_id=caller, vector=[0.0] * 768, k=8)

        self.assertEqual(hits, [])
        statement, params = db.execute.call_args.args
        self.assertIn("user_id = :user_id", str(statement))
        self.assertIn("embedding_model = :model", str(statement))
        self.assertEqual(params["user_id"], caller)


class OpaqueReferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_task_reference_replay_fails_for_another_user(self):
        owner, attacker, task_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        reference = task_refs.opaque_task_reference(owner, task_id)
        # Attacker's own task list contains the same task id (worst case:
        # ids alone must never resolve without the owner digest).
        # scalar_one_or_none=None drives the legacy scan fallback path.
        db = _session_with(SimpleNamespace(
            scalar_one_or_none=Mock(return_value=None),
            scalars=Mock(return_value=SimpleNamespace(all=Mock(
                return_value=[task_id])))))

        resolved = await task_refs.resolve_task_reference(
            db, attacker, reference)

        self.assertIsNone(resolved)

    async def test_task_reference_resolves_for_owner(self):
        owner, task_id = uuid.uuid4(), uuid.uuid4()
        reference = task_refs.opaque_task_reference(owner, task_id)
        db = _session_with(SimpleNamespace(
            scalar_one_or_none=Mock(return_value=None),
            scalars=Mock(return_value=SimpleNamespace(all=Mock(
                return_value=[task_id])))))

        resolved = await task_refs.resolve_task_reference(
            db, owner, reference)

        self.assertEqual(resolved, task_id)

    async def test_action_reference_replay_fails_for_another_user(self):
        owner = SimpleNamespace(id=uuid.uuid4())
        attacker = SimpleNamespace(id=uuid.uuid4())
        pending_id = uuid.uuid4()
        reference = action_service.opaque_action_reference(owner.id, pending_id)
        db = _session_with(SimpleNamespace(
            scalars=Mock(return_value=SimpleNamespace(all=Mock(
                return_value=[pending_id])))))

        resolved = await action_service.resolve_action_reference(
            db, attacker, reference)

        self.assertIsNone(resolved)

    async def test_malformed_references_never_resolve(self):
        db = _session_with(_empty_result())

        self.assertIsNone(await task_refs.resolve_task_reference(
            db, uuid.uuid4(), "not-a-reference"))
        self.assertIsNone(await action_service.resolve_action_reference(
            db, SimpleNamespace(id=uuid.uuid4()), "not-a-reference"))


class AuthenticationBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_credentials_rejected(self):
        with self.assertRaises(HTTPException) as raised:
            await get_current_user(None, _session_with(_empty_result()))

        self.assertEqual(raised.exception.status_code, 401)

    def test_none_algorithm_token_rejected(self):
        token = pyjwt.encode(
            {"sub": str(uuid.uuid4()), "aud": "authenticated"}, key="",
            algorithm="none")

        with self.assertRaises(Exception):
            decode_supabase_token(token)

    def test_wrong_audience_token_rejected(self):
        token = pyjwt.encode(
            {"sub": str(uuid.uuid4()), "aud": "someone-else"},
            key="unit-test-secret", algorithm="HS256")

        with self.assertRaises(Exception):
            decode_supabase_token(token)


if __name__ == "__main__":
    unittest.main()
