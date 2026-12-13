"""Wiring tests for transaction-local RLS context.

These prove the application declares the right identity on its sessions
(SET LOCAL statements, ordering, allowlists, factory wiring). They are not
proof of PostgreSQL enforcement: that is covered by
test_rls_postgres.py against a real database.
"""

import os
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app import db_context  # noqa: E402
from app.db_context import (  # noqa: E402
    MAINTENANCE_JOBS,
    RLSAwareSession,
    clear_db_context,
    maintenance_job,
    reapply_context,
    set_request_user,
)
from app.users import dependencies as user_dependencies  # noqa: E402
from app.users import routers as users_routers  # noqa: E402

USER = uuid.uuid4()
VERSIONS_DIR = os.path.join(os.path.dirname(__file__), "..", "alembic", "versions")
RLS_MIGRATION = os.path.join(VERSIONS_DIR, "2bc3a4d67e95_enable_rls_owner_policies.py")

EXPECTED_TABLES = {
    "users": "id",
    "feature_entitlements": "user_id",
    "tasks": "user_id",
    "task_series": "user_id",
    "task_events": "user_id",
    "task_event_outbox": "user_id",
    "brain_dumps": "user_id",
    "checkins": "user_id",
    "memory_chunks": "user_id",
    "ai_conversations": "user_id",
    "ai_interactions": "user_id",
    "pending_actions": "user_id",
    "ai_usage_logs": "user_id",
    "wins": "user_id",
}


class RecordingDB:
    def __init__(self, *, user_row=None, tombstone_present=False):
        self.statements = []
        self.user_row = user_row
        self.tombstone_present = tombstone_present

    async def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append((sql, params or {}))
        if "FROM deleted_user_identities" in sql:
            hit = USER if self.tombstone_present else None
            return SimpleNamespace(
                scalar_one_or_none=lambda: hit,
                first=lambda: (hit,) if hit else None,
                rowcount=0,
            )
        if "FROM users" in sql:
            row = self.user_row
            return SimpleNamespace(
                scalar_one_or_none=lambda: row[0] if row else None,
                first=lambda: row,
                rowcount=0,
            )
        return SimpleNamespace(
            scalar_one_or_none=lambda: None,
            first=lambda: None,
            rowcount=0,
        )

    def sql(self):
        return " ".join(statement for statement, _ in self.statements)


class RLSContextWiringTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clear_db_context()

    def tearDown(self):
        clear_db_context()

    async def test_set_request_user_declares_transaction_local_identity(self):
        db = RecordingDB()
        await set_request_user(db, USER)
        self.assertEqual(len(db.statements), 1)
        statement, params = db.statements[0]
        self.assertIn("set_config('app.current_user_id'", statement)
        self.assertIn(", true)", statement)
        self.assertEqual(params.get("user_id"), str(USER))

    async def test_set_request_user_rejects_non_uuid(self):
        with self.assertRaises(TypeError):
            await set_request_user(RecordingDB(), "not-a-uuid")

    async def test_reapply_is_silent_without_context(self):
        db = RecordingDB()
        await reapply_context(db)
        self.assertEqual(db.statements, [])

    async def test_reapply_restores_user_after_commit(self):
        db = RecordingDB()
        await set_request_user(db, USER)
        db.statements.clear()
        await reapply_context(db)
        self.assertEqual(len(db.statements), 1)
        self.assertIn("app.current_user_id", db.sql())

    async def test_commit_defers_restamp_until_the_next_statement(self):
        session = RLSAwareSession()
        with patch.object(
            db_context, "reapply_context", new=AsyncMock()
        ) as reapply, patch.object(
            AsyncSession, "execute", new=AsyncMock(return_value="ok")
        ), patch.object(
            AsyncSession, "commit", new=AsyncMock()
        ), patch.object(
            AsyncSession, "refresh", new=AsyncMock()
        ):
            await session.commit()
            reapply.assert_not_awaited()
            await session.execute("SELECT 1")
            reapply.assert_awaited_once()
            await session.refresh(object())
            reapply.assert_awaited_once()
            await session.commit()
            reapply.assert_awaited_once()
            await session.execute("SELECT 1")
            self.assertEqual(reapply.await_count, 2)

    async def test_statements_without_a_prior_commit_issue_no_restamp(self):
        session = RLSAwareSession()
        with patch.object(
            db_context, "reapply_context", new=AsyncMock()
        ) as reapply, patch.object(
            AsyncSession, "execute", new=AsyncMock(return_value="ok")
        ):
            await session.execute("SELECT 1")
            await session.execute("SELECT 2")
            reapply.assert_not_awaited()

    async def test_maintenance_job_rejects_unknown_names(self):
        with self.assertRaises(ValueError):
            async with maintenance_job(RecordingDB(), "evil-job"):
                pass

    async def test_maintenance_job_sets_and_clears_job_context(self):
        job = "app.memory.tasks.sweep_memory_index_job"
        db = RecordingDB()
        async with maintenance_job(db, job):
            statement, params = db.statements[0]
            self.assertIn("app.maintenance_job", statement)
            self.assertIn(", true)", statement)
            self.assertEqual(params.get("job"), job)
            db.statements.clear()
            await reapply_context(db)
            self.assertEqual(len(db.statements), 1)
            self.assertEqual(db.statements[0][1].get("job"), job)
        db.statements.clear()
        await reapply_context(db)
        self.assertEqual(db.statements, [])

    async def test_setting_user_clears_job_context(self):
        db = RecordingDB()
        async with maintenance_job(db, "app.tasks_celery.check_reminders"):
            await set_request_user(db, USER)
            await reapply_context(db)
        kinds = [
            "job" if "app.maintenance_job" in sql else "user"
            for sql, _ in db.statements
        ]
        self.assertEqual(kinds, ["job", "user", "user"])

    async def test_session_factories_use_rls_aware_sessions(self):
        from app.database import AsyncSessionLocal

        self.assertIs(AsyncSessionLocal.class_, RLSAwareSession)

    async def test_celery_sessions_use_rls_aware_sessions(self):
        from app.celery_database import celery_db_session

        async with celery_db_session() as db:
            self.assertIsInstance(db, RLSAwareSession)

    async def test_auth_sets_identity_before_profile_select(self):
        from fastapi import HTTPException

        db = RecordingDB()
        with patch.object(
            user_dependencies, "decode_supabase_token",
            return_value={"sub": str(USER)},
        ):
            # No profile row exists in the fake, so lookup ends in 404; the
            # ordering assertion below is what this test proves.
            with self.assertRaises(HTTPException) as raised:
                await user_dependencies.get_current_user(
                    SimpleNamespace(credentials="token"), db
                )
        self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(len(db.statements), 3)
        first_sql, first_params = db.statements[0]
        self.assertIn("set_config('app.current_user_id'", first_sql)
        self.assertEqual(first_params.get("user_id"), str(USER))
        self.assertIn("FROM users", db.statements[1][0])
        self.assertIn("FROM deleted_user_identities", db.statements[2][0])

    async def test_auth_skips_tombstone_lookup_when_profile_exists(self):
        user = SimpleNamespace(id=USER, ai_processing_enabled=True)
        db = RecordingDB(user_row=(user, True))
        with patch.object(
            user_dependencies, "decode_supabase_token",
            return_value={"sub": str(USER), "email": "u@example.test"},
        ):
            current = await user_dependencies.get_current_user(
                SimpleNamespace(credentials="token"), db
            )
        self.assertIs(current, user)
        self.assertEqual(current.feature_ai_enabled, True)
        # Identity stamp + profile fetch only: no tombstone round trip.
        self.assertEqual(len(db.statements), 2)
        self.assertNotIn(
            "deleted_user_identities",
            " ".join(sql for sql, _ in db.statements),
        )

    async def test_auth_returns_gone_for_tombstoned_user(self):
        from fastapi import HTTPException

        db = RecordingDB(tombstone_present=True)
        with patch.object(
            user_dependencies, "decode_supabase_token",
            return_value={"sub": str(USER)},
        ):
            with self.assertRaises(HTTPException) as raised:
                await user_dependencies.get_current_user(
                    SimpleNamespace(credentials="token"), db
                )
        self.assertEqual(raised.exception.status_code, 410)

    async def test_deletion_route_sets_identity_before_service(self):
        seen = []

        async def fake_service(db, user_id):
            seen.append((list(db.statements), user_id))
            return {"status": "deleted"}

        db = RecordingDB()
        with patch.object(
            users_routers, "decode_supabase_token",
            return_value={"sub": str(USER)},
        ), patch.object(users_routers, "delete_user_account", side_effect=fake_service):
            await users_routers.delete_my_account(
                SimpleNamespace(credentials="token"), db
            )
        statements, user_id = seen[0]
        self.assertEqual(user_id, USER)
        self.assertIn("set_config('app.current_user_id'", statements[0][0])


class RLSMigrationDriftTests(unittest.TestCase):
    @staticmethod
    def _migration_module():
        import importlib.util

        spec = importlib.util.spec_from_file_location("rls_migration", RLS_MIGRATION)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def _migration_source():
        with open(RLS_MIGRATION, encoding="utf-8") as handle:
            return handle.read()

    def test_policies_cover_every_user_table(self):
        module = self._migration_module()
        self.assertEqual(module.revision, "2bc3a4d67e95")
        self.assertEqual(module.down_revision, "94c83df7bae6")
        self.assertEqual(dict(module.USER_TABLES), EXPECTED_TABLES)
        source = self._migration_source()
        for fragment in (
            "ENABLE ROW LEVEL SECURITY",
            "FORCE ROW LEVEL SECURITY",
            "FOR ALL TO PUBLIC",
            "current_setting('app.current_user_id', true)::uuid",
            "current_setting('app.maintenance_job', true) IN",
            "WITH CHECK",
        ):
            self.assertIn(fragment, source)

    def test_policies_fail_closed_on_missing_context(self):
        source = self._migration_source()
        # The `true` third argument returns NULL instead of raising, so a
        # missing setting matches no rows rather than erroring.
        self.assertNotIn("current_setting('app.current_user_id')", source)
        self.assertNotIn("current_setting('app.maintenance_job')", source)

    def test_maintenance_allowlist_matches_app_constant(self):
        module = self._migration_module()
        self.assertEqual(set(module.MAINTENANCE_JOBS), set(MAINTENANCE_JOBS))

    def test_downgrade_removes_policies_and_force(self):
        source = self._migration_source()
        downgrade = source.split("def downgrade")[1]
        for fragment in (
            "DROP POLICY IF EXISTS {table}_owner_access",
            "DROP POLICY IF EXISTS {table}_maintenance_access",
            "NO FORCE ROW LEVEL SECURITY",
            "DISABLE ROW LEVEL SECURITY",
        ):
            self.assertIn(fragment, downgrade)
        # memory_chunks had RLS enabled before this migration; restore that.
        self.assertIn("ALTER TABLE memory_chunks ENABLE ROW LEVEL SECURITY", downgrade)


if __name__ == "__main__":
    unittest.main()
