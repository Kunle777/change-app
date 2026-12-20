import importlib.util
import os
import re
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from fastapi import HTTPException  # noqa: E402

from app.ai import action_service  # noqa: E402
from app.memory import indexer, policy, retrieval  # noqa: E402
from app.memory import routers as memory_routers  # noqa: E402
from app.memory.policy import MemoryAccess  # noqa: E402
from app.memory.retrieval import RetrievalResult  # noqa: E402
from app.users.models import User  # noqa: E402

USER = uuid.uuid4()
VERSIONS_DIR = os.path.join(os.path.dirname(__file__), "..", "alembic", "versions")
CONSENT_MIGRATION = os.path.join(VERSIONS_DIR, "94c83df7bae6_add_ai_processing_consent.py")


class PermissionDB:
    def __init__(self, row):
        self.row = row

    async def execute(self, *_args, **_kwargs):
        return SimpleNamespace(first=lambda: self.row)


class RecordingDB:
    """Records statements so tests can prove what was (not) written."""

    def __init__(self, row=None):
        self.row = row
        self.statements = []
        self.commits = 0

    async def execute(self, statement, params=None):
        self.statements.append((str(statement), params))
        return SimpleNamespace(first=lambda: self.row, rowcount=0)

    async def commit(self):
        self.commits += 1

    def sql(self):
        return " ".join(statement for statement, _ in self.statements).lower()


class PreloadedConsentTests(unittest.IsolatedAsyncioTestCase):
    """Policy checks reuse the auth-preloaded row instead of re-querying."""

    def _user(self, **overrides):
        values = {
            "ai_processing_enabled": True,
            "personal_memory_enabled": True,
            "feature_ai_enabled": None,
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    async def test_ai_check_uses_preloaded_row_without_query(self):
        db = RecordingDB()

        access = await policy.ai_processing_allowed(db, USER, user=self._user())

        self.assertTrue(access.allowed)
        self.assertEqual(access.reason, "ok")
        self.assertEqual(db.statements, [])

    async def test_preloaded_consent_off_still_denies(self):
        db = RecordingDB()
        user = self._user(ai_processing_enabled=False)

        access = await policy.ai_processing_allowed(db, USER, user=user)

        self.assertFalse(access.allowed)
        self.assertEqual(access.reason, "consent_off")
        self.assertEqual(db.statements, [])

    async def test_preloaded_entitlement_off_still_denies(self):
        db = RecordingDB()
        user = self._user(feature_ai_enabled=False)

        access = await policy.ai_processing_allowed(db, USER, user=user)

        self.assertFalse(access.allowed)
        self.assertEqual(access.reason, "ai_disabled")
        self.assertEqual(db.statements, [])

    async def test_combined_and_memory_checks_use_preloaded_row(self):
        db = RecordingDB()
        user = self._user()

        memory_access, ai_access = await policy.combined_access(db, USER, user=user)
        single = await policy.memory_access(db, USER, user=user)

        self.assertTrue(memory_access.allowed)
        self.assertTrue(ai_access.allowed)
        self.assertTrue(single.allowed)
        self.assertEqual(db.statements, [])

    async def test_user_without_preloaded_entitlement_falls_back_to_query(self):
        db = RecordingDB(row=(True, None))
        user = SimpleNamespace(ai_processing_enabled=True)

        access = await policy.ai_processing_allowed(db, USER, user=user)

        self.assertTrue(access.allowed)
        self.assertEqual(len(db.statements), 1)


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
    def __init__(self, result=None):
        self.execute = AsyncMock(return_value=FakeResult(result))
        self.commit = AsyncMock()
        self.rollback = AsyncMock()


class ConsentDefaultTests(unittest.TestCase):
    def test_default_consent_is_off(self):
        column = User.__table__.c.ai_processing_enabled
        self.assertFalse(column.nullable)
        self.assertFalse(column.default.arg)
        self.assertEqual(str(column.server_default.arg).lower(), "false")


class AIGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_ai_blocked_when_consent_off(self):
        access = await policy.ai_processing_allowed(PermissionDB((False, True)), USER)
        self.assertFalse(access.allowed)
        self.assertEqual(access.reason, "consent_off")

    async def test_ai_requires_entitlement_as_well_as_consent(self):
        denied = await policy.ai_processing_allowed(PermissionDB((True, False)), USER)
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.reason, "ai_disabled")

    async def test_enabling_consent_allows_eligible_processing(self):
        access = await policy.ai_processing_allowed(PermissionDB((True, True)), USER)
        self.assertTrue(access.allowed)
        self.assertEqual(access.reason, "ok")

    async def test_missing_user_is_not_allowed(self):
        access = await policy.ai_processing_allowed(PermissionDB(None), USER)
        self.assertFalse(access.allowed)
        self.assertEqual(access.reason, "no_user")

    async def test_personal_memory_consent_remains_independent(self):
        memory_off = await policy.memory_access(PermissionDB((False, True, True)), USER)
        self.assertFalse(memory_off.allowed)
        self.assertEqual(memory_off.reason, "memory_off")
        ai_only = await policy.memory_access(PermissionDB((True, True, False)), USER)
        self.assertFalse(ai_only.allowed)
        self.assertEqual(ai_only.reason, "consent_off")
        both_on = await policy.memory_access(PermissionDB((True, True, True)), USER)
        self.assertTrue(both_on.allowed)


class LockedConsentTests(unittest.IsolatedAsyncioTestCase):
    async def test_final_provider_gate_locks_and_rechecks_consent(self):
        db = RecordingDB(row=(False, True))

        access = await policy.lock_ai_processing_access(db, USER)

        self.assertFalse(access.allowed)
        self.assertEqual(access.reason, "consent_off")
        self.assertEqual(len(db.statements), 1)
        sql = db.sql()
        self.assertIn("for share of u", sql)
        self.assertIn("ai_processing_enabled", sql)


class ConsentSettingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabling_ai_processing_deletes_nothing(self):
        db = RecordingDB()
        result = await policy.set_ai_processing(db, USER, False)
        self.assertEqual(result, {"ai_processing": False})
        self.assertIn("update users set ai_processing_enabled", db.sql())
        self.assertNotIn("delete from", db.sql())
        self.assertEqual(db.commits, 1)

    async def test_enabling_ai_processing_deletes_nothing(self):
        db = RecordingDB()
        result = await policy.set_ai_processing(db, USER, True)
        self.assertEqual(result, {"ai_processing": True})
        self.assertNotIn("delete from", db.sql())

    async def test_personal_memory_purge_behaviour_remains_intact(self):
        db = RecordingDB()
        result = await policy.set_personal_memory(db, USER, False)
        self.assertFalse(result["enabled"])
        self.assertIn("delete from memory_chunks", db.sql())
        for original in ("brain_dumps", "checkins", "ai_interactions", "tasks"):
            self.assertNotIn(f"delete from {original}", db.sql())

    async def test_settings_api_round_trips_both_flags(self):
        user = SimpleNamespace(
            id=USER, personal_memory_enabled=False, ai_processing_enabled=False
        )
        db = RecordingDB()
        result = await memory_routers.update_memory_settings(
            memory_routers.MemorySetting(enabled=None, ai_processing=True), user, db
        )
        self.assertTrue(result["ai_processing"])
        self.assertFalse(result["enabled"])
        self.assertNotIn("delete from", db.sql())

        user.ai_processing_enabled = True
        with patch.object(
            memory_routers, "combined_access",
            new=AsyncMock(
                return_value=(MemoryAccess(False, "memory_off"), MemoryAccess(True, "ok"))
            ),
        ):
            fetched = await memory_routers.get_memory_settings(user, db)
        self.assertEqual(
            fetched,
            {
                "enabled": False,
                "effective": False,
                "reason": "memory_off",
                "ai_processing": True,
                "ai_effective": True,
                "ai_reason": "ok",
            },
        )

    async def test_settings_api_rejects_empty_patch(self):
        user = SimpleNamespace(
            id=USER, personal_memory_enabled=False, ai_processing_enabled=False
        )
        with self.assertRaises(HTTPException) as raised:
            await memory_routers.update_memory_settings(
                memory_routers.MemorySetting(), user, RecordingDB()
            )
        self.assertEqual(raised.exception.status_code, 422)


class IndexerConsentTests(unittest.IsolatedAsyncioTestCase):
    async def test_indexing_skips_without_purge_on_consent_off(self):
        db = RecordingDB()
        with patch.object(
            indexer, "memory_access",
            new=AsyncMock(return_value=MemoryAccess(False, "consent_off")),
        ), patch.object(indexer, "load_source", new=AsyncMock()) as load_mock, patch.object(
            indexer, "embed_texts", new=AsyncMock()
        ) as embed_mock:
            count = await indexer.index_source(
                db, source_type="brain_dump", source_id=uuid.uuid4(), user_id=USER
            )
        self.assertEqual(count, 0)
        load_mock.assert_not_awaited()
        embed_mock.assert_not_awaited()
        self.assertNotIn("delete from", db.sql())
        self.assertEqual(db.commits, 0)

    async def test_indexing_still_purges_on_memory_off(self):
        db = RecordingDB()
        with patch.object(
            indexer, "memory_access",
            new=AsyncMock(return_value=MemoryAccess(False, "memory_off")),
        ):
            count = await indexer.index_source(
                db, source_type="brain_dump", source_id=uuid.uuid4(), user_id=USER
            )
        self.assertEqual(count, 0)
        self.assertIn("delete from memory_chunks", db.sql())
        self.assertEqual(db.commits, 1)

    async def test_blocked_retrieval_names_consent_when_consent_off(self):
        section = retrieval.memory_prompt_section(
            RetrievalResult("blocked", reason="consent_off")
        )
        self.assertIn("AI processing", section)


class ConfirmWithoutConsentTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_confirmation_works_without_ai_processing(self):
        pending = SimpleNamespace(
            id=uuid.uuid4(),
            status="pending",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            tool_name="update_task",
            arguments={"task_id": str(uuid.uuid4()), "priority": "high"},
            outcome=None,
        )
        user = SimpleNamespace(id=uuid.uuid4(), ai_processing_enabled=False)
        db = FakeSession(pending)
        with patch.object(
            action_service,
            "execute_tool",
            new=AsyncMock(return_value={"status": "updated", "task_id": pending.arguments["task_id"]}),
        ):
            result = await action_service.confirm_pending_action(db, user, pending.id)
        self.assertEqual(result["status"], "updated")
        self.assertEqual(pending.status, "confirmed")

    async def test_direct_rejection_works_without_ai_processing(self):
        pending = SimpleNamespace(
            id=uuid.uuid4(),
            status="pending",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            outcome=None,
        )
        user = SimpleNamespace(id=uuid.uuid4(), ai_processing_enabled=False)
        db = FakeSession(pending)
        result = await action_service.reject_pending_action(db, user, pending.id)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(pending.status, "rejected")


class ConsentMigrationTests(unittest.TestCase):
    @staticmethod
    def _load_migration():
        spec = importlib.util.spec_from_file_location(
            "consent_migration", CONSENT_MIGRATION
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_migration_has_correct_upgrade_downgrade_definitions(self):
        import inspect

        module = self._load_migration()
        self.assertEqual(module.revision, "94c83df7bae6")
        self.assertEqual(module.down_revision, "b318d2f7c641")
        self.assertIn("ai_processing_enabled", inspect.getsource(module.upgrade))
        self.assertIn("ai_processing_enabled", inspect.getsource(module.downgrade))

    def test_migration_chain_has_one_head(self):
        revisions = set()
        down_revisions = set()
        for name in os.listdir(VERSIONS_DIR):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(VERSIONS_DIR, name), encoding="utf-8") as handle:
                content = handle.read()
            revision = re.search(r"^revision[^=]*=\s*[\"']([^\"']+)", content, re.M)
            self.assertIsNotNone(revision, name)
            revisions.add(revision.group(1))
            for match in re.finditer(
                r"down_revision[^=]*=\s*(\([^)]*\)|[\"'][^\"']*[\"']|None)", content
            ):
                down_revisions.update(re.findall(r"[\"']([0-9a-z_]+)[\"']", match.group(1)))
        down_revisions.discard("None")
        heads = revisions - down_revisions
        self.assertEqual(heads, {"a7e4c1d9f306"})


if __name__ == "__main__":
    unittest.main()
