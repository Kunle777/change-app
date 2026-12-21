"""Real PostgreSQL Row-Level Security enforcement tests.

Run against a DISPOSABLE test database migrated to the current head
(including the RLS policy migration). Never point this at production
or shared data.

The suite MUST connect as a restricted (NOBYPASSRLS, non-owner) role:
superusers and table owners bypass RLS, which would make every
isolation assertion pass vacuously. Set up the role once per database:

    docker exec elvyn-pg-test psql -U postgres -d elvyn_rls_test -c "
      CREATE ROLE elvyn_rls_test WITH LOGIN NOSUPERUSER NOBYPASSRLS
        PASSWORD 'elvyn_test_pw';
      GRANT CONNECT ON DATABASE elvyn_rls_test TO elvyn_rls_test;
      GRANT USAGE ON SCHEMA public TO elvyn_rls_test;
      GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public
        TO elvyn_rls_test;
      GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public
        TO elvyn_rls_test;"

    $env:RLS_TEST_DATABASE_URL = 'postgresql://elvyn_rls_test:elvyn_test_pw@127.0.0.1:5433/elvyn_rls_test'
    python -m pytest tests/test_rls_postgres.py -m postgres_integration -q -p no:cacheprovider

The database name must contain "test" or every test fails closed.
"""

import os
import unittest
import uuid
from unittest.mock import AsyncMock, patch

import pytest

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.exc import DBAPIError  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

RLS_TEST_DATABASE_URL = os.getenv("RLS_TEST_DATABASE_URL")
if RLS_TEST_DATABASE_URL:
    parsed_url = make_url(RLS_TEST_DATABASE_URL)
    if parsed_url.drivername in {"postgres", "postgresql"}:
        parsed_url = parsed_url.set(drivername="postgresql+asyncpg")
    RLS_TEST_DATABASE_URL = parsed_url.render_as_string(hide_password=False)
    os.environ["DATABASE_URL"] = RLS_TEST_DATABASE_URL
TEST_DATABASE_NAME = (
    make_url(RLS_TEST_DATABASE_URL).database if RLS_TEST_DATABASE_URL else None
)

TASK_COLUMNS = "(id, user_id, title, priority, status)"
EMBEDDING = [1.0] + [0.0] * 767


async def _as_user(conn, user_id):
    await conn.execute(
        text("SELECT set_config('app.current_user_id', :u, true)"),
        {"u": str(user_id)},
    )


async def _as_job(conn, job):
    await conn.execute(
        text("SELECT set_config('app.maintenance_job', :job, true)"),
        {"job": job},
    )


@unittest.skipUnless(
    RLS_TEST_DATABASE_URL,
    "Set RLS_TEST_DATABASE_URL to a disposable, migrated PostgreSQL test database",
)
@pytest.mark.postgres_integration
class RLSEnforcementTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        if not TEST_DATABASE_NAME or "test" not in TEST_DATABASE_NAME.lower():
            self.fail(
                "RLS_TEST_DATABASE_URL must target a database whose name contains 'test'"
            )
        self.engines = []
        self.user_a = uuid.uuid4()
        self.user_b = uuid.uuid4()
        self.task_a = uuid.uuid4()
        self.task_b = uuid.uuid4()
        engine = self.make_engine()
        async with engine.begin() as conn:
            database_name = await conn.scalar(text("SELECT current_database()"))
            if "test" not in database_name.lower():
                self.fail("Refusing to write to a database not named as a test database")
            await _as_job(conn, "app.memory.tasks.sweep_memory_index_job")
            for user_id in (self.user_a, self.user_b):
                await conn.execute(
                    text(
                        "INSERT INTO users (id, dnd_bypass_enabled) "
                        "VALUES (:id, false)"
                    ),
                    {"id": user_id},
                )
            await conn.execute(
                text(
                    f"INSERT INTO tasks {TASK_COLUMNS} "
                    "VALUES (:id, :user_id, 'task-a', 'low', 'pending')"
                ),
                {"id": self.task_a, "user_id": self.user_a},
            )
            await conn.execute(
                text(
                    f"INSERT INTO tasks {TASK_COLUMNS} "
                    "VALUES (:id, :user_id, 'task-b', 'low', 'pending')"
                ),
                {"id": self.task_b, "user_id": self.user_b},
            )

    async def asyncTearDown(self):
        try:
            engine = self.make_engine()
            async with engine.begin() as conn:
                await _as_job(conn, "app.memory.tasks.sweep_memory_index_job")
                for user_id in (self.user_a, self.user_b):
                    await conn.execute(
                        text("DELETE FROM memory_chunks WHERE user_id = :u"),
                        {"u": user_id},
                    )
                    await conn.execute(
                        text("DELETE FROM brain_dumps WHERE user_id = :u"),
                        {"u": user_id},
                    )
                    await conn.execute(
                        text("DELETE FROM tasks WHERE user_id = :u"),
                        {"u": user_id},
                    )
                    await conn.execute(
                        text("DELETE FROM users WHERE id = :u"), {"u": user_id}
                    )
        finally:
            for engine in self.engines:
                await engine.dispose()

    def make_engine(self, **kwargs):
        kwargs.setdefault("poolclass", NullPool)
        engine = create_async_engine(
            RLS_TEST_DATABASE_URL,
            connect_args={"statement_cache_size": 0},
            **kwargs,
        )
        self.engines.append(engine)
        return engine

    async def _task_titles(self, engine, user_id):
        async with engine.begin() as conn:
            if user_id is not None:
                await _as_user(conn, user_id)
            rows = (
                await conn.execute(text("SELECT title FROM tasks ORDER BY title"))
            ).all()
            await conn.rollback()
            return [row.title for row in rows]

    async def test_cross_user_select_denied(self):
        engine = self.make_engine()
        self.assertEqual(await self._task_titles(engine, self.user_a), ["task-a"])
        self.assertEqual(await self._task_titles(engine, self.user_b), ["task-b"])

    async def test_missing_context_fails_closed(self):
        engine = self.make_engine()
        self.assertEqual(await self._task_titles(engine, None), [])
        async with engine.begin() as conn:
            with self.assertRaisesRegex(DBAPIError, "row-level security"):
                await conn.execute(
                    text(
                        f"INSERT INTO tasks {TASK_COLUMNS} "
                        "VALUES (:id, :user_id, 'no-context', 'low', 'pending')"
                    ),
                    {"id": uuid.uuid4(), "user_id": self.user_a},
                )
            await conn.rollback()

    async def test_cross_user_insert_blocked(self):
        engine = self.make_engine()
        async with engine.begin() as conn:
            await _as_user(conn, self.user_a)
            with self.assertRaisesRegex(DBAPIError, "row-level security"):
                await conn.execute(
                    text(
                        f"INSERT INTO tasks {TASK_COLUMNS} "
                        "VALUES (:id, :user_id, 'forged', 'low', 'pending')"
                    ),
                    {"id": uuid.uuid4(), "user_id": self.user_b},
                )
            await conn.rollback()

    async def test_cross_user_update_delete_blocked(self):
        engine = self.make_engine()
        async with engine.begin() as conn:
            await _as_user(conn, self.user_a)
            updated = await conn.execute(
                text("UPDATE tasks SET title = 'hijacked' WHERE user_id = :u"),
                {"u": self.user_b},
            )
            deleted = await conn.execute(
                text("DELETE FROM tasks WHERE user_id = :u"), {"u": self.user_b}
            )
            self.assertEqual(updated.rowcount, 0)
            self.assertEqual(deleted.rowcount, 0)
            await conn.rollback()
        self.assertEqual(await self._task_titles(engine, self.user_b), ["task-b"])

    async def test_ownership_reassignment_blocked(self):
        engine = self.make_engine()
        async with engine.begin() as conn:
            await _as_user(conn, self.user_a)
            with self.assertRaisesRegex(DBAPIError, "row-level security"):
                await conn.execute(
                    text("UPDATE tasks SET user_id = :new WHERE id = :id"),
                    {"new": self.user_b, "id": self.task_a},
                )
            await conn.rollback()

    async def test_child_records_cannot_expose_parent_data(self):
        engine = self.make_engine()
        async with engine.begin() as conn:
            await _as_user(conn, self.user_a)
            rows = (
                await conn.execute(
                    text("SELECT id FROM tasks WHERE id = :id"), {"id": self.task_b}
                )
            ).all()
            self.assertEqual(rows, [])
            await conn.execute(
                text(
                    "INSERT INTO task_events (id, task_id, user_id, event_type, occurred_at) "
                    "VALUES (:id, :task_id, :user_id, 'created', now())"
                ),
                {"id": uuid.uuid4(), "task_id": self.task_b, "user_id": self.user_a},
            )
            await conn.rollback()

    async def test_no_leak_across_pooled_transactions(self):
        engine = self.make_engine(poolclass=None, pool_size=1, max_overflow=0)
        self.assertEqual(await self._task_titles(engine, self.user_a), ["task-a"])
        self.assertEqual(await self._task_titles(engine, None), [])
        titles_b = await self._task_titles(engine, self.user_b)
        self.assertEqual(titles_b, ["task-b"])

    async def test_maintenance_job_passes_and_unknown_is_denied(self):
        engine = self.make_engine()

        async def titles_as_job(job):
            async with engine.begin() as conn:
                await _as_job(conn, job)
                rows = (
                    await conn.execute(text("SELECT title FROM tasks ORDER BY title"))
                ).all()
                await conn.rollback()
                return [row.title for row in rows]

        self.assertEqual(
            await titles_as_job("app.memory.tasks.sweep_memory_index_job"),
            ["task-a", "task-b"],
        )
        self.assertEqual(await titles_as_job("not-a-real-job"), [])

    async def test_privileged_deletion_works_through_designed_path(self):
        from app.users.deletion import delete_user_account

        victim = uuid.uuid4()
        engine = self.make_engine()
        async with engine.begin() as conn:
            await _as_job(conn, "app.memory.tasks.sweep_memory_index_job")
            await conn.execute(
                text(
                    "INSERT INTO users (id, dnd_bypass_enabled) "
                    "VALUES (:id, false)"
                ),
                {"id": victim},
            )
            await conn.execute(
                text(
                    f"INSERT INTO tasks {TASK_COLUMNS} "
                    "VALUES (:id, :user_id, 'victim-task', 'low', 'pending')"
                ),
                {"id": uuid.uuid4(), "user_id": victim},
            )
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as db:
            await _as_user(db, victim)
            result = await delete_user_account(db, victim)
        self.assertEqual(result["status"], "deleted")
        self.assertFalse(result["already_deleted"])
        async with engine.begin() as conn:
            await _as_job(conn, "app.memory.tasks.sweep_memory_index_job")
            remaining = await conn.scalar(
                text("SELECT count(*) FROM tasks WHERE user_id = :u"), {"u": victim}
            )
            user_left = await conn.scalar(
                text("SELECT count(*) FROM users WHERE id = :u"), {"u": victim}
            )
            others = await conn.scalar(
                text("SELECT count(*) FROM tasks WHERE user_id = :u"),
                {"u": self.user_a},
            )
            await conn.rollback()
        self.assertEqual(remaining, 0)
        self.assertEqual(user_left, 0)
        self.assertEqual(others, 1)

    async def test_consent_and_indexing_flows_with_context(self):
        from app.memory import indexer
        from app.memory.policy import memory_access

        engine = self.make_engine()
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        source_id = uuid.uuid4()
        try:
            async with sessions() as db:
                await _as_user(db, self.user_a)
                await db.execute(
                    text(
                        "UPDATE users SET personal_memory_enabled = true, "
                        "ai_processing_enabled = true WHERE id = :u"
                    ),
                    {"u": self.user_a},
                )
                await db.execute(
                    text(
                        "INSERT INTO brain_dumps (id, user_id, content) "
                        "VALUES (:id, :u, 'RLS consent probe')"
                    ),
                    {"id": source_id, "u": self.user_a},
                )
                access = await memory_access(db, self.user_a)
                self.assertTrue(access.allowed)
                with patch.object(
                    indexer, "embed_texts", new=AsyncMock(return_value=[EMBEDDING])
                ):
                    indexed = await indexer.index_source(
                        db,
                        source_type="brain_dump",
                        source_id=source_id,
                        user_id=self.user_a,
                    )
                self.assertEqual(indexed, 1)
                # index_source commits, which clears the transaction-local
                # RLS stamp (production sessions re-stamp via RLSAwareSession;
                # this plain session must re-stamp explicitly).
                await _as_user(db, self.user_a)
                await db.execute(
                    text("UPDATE users SET ai_processing_enabled = false WHERE id = :u"),
                    {"u": self.user_a},
                )
                blocked = await memory_access(db, self.user_a)
                self.assertFalse(blocked.allowed)
                self.assertEqual(blocked.reason, "consent_off")
                await db.commit()
            async with sessions() as db:
                await _as_user(db, self.user_a)
                with patch.object(
                    indexer, "embed_texts", new=AsyncMock(return_value=[EMBEDDING])
                ) as embed:
                    skipped = await indexer.index_source(
                        db,
                        source_type="brain_dump",
                        source_id=source_id,
                        user_id=self.user_a,
                    )
                self.assertEqual(skipped, 0)
                embed.assert_not_awaited()
                chunks = await db.scalar(
                    text("SELECT count(*) FROM memory_chunks WHERE user_id = :u"),
                    {"u": self.user_a},
                )
                self.assertEqual(chunks, 1)
                await db.rollback()
        finally:
            async with sessions() as db:
                await _as_user(db, self.user_a)
                await db.execute(
                    text("DELETE FROM memory_chunks WHERE user_id = :u"),
                    {"u": self.user_a},
                )
                await db.execute(
                    text("DELETE FROM brain_dumps WHERE id = :id"), {"id": source_id}
                )
                await db.execute(
                    text(
                        "UPDATE users SET personal_memory_enabled = false, "
                        "ai_processing_enabled = false WHERE id = :u"
                    ),
                    {"u": self.user_a},
                )
                await db.commit()


if __name__ == "__main__":
    unittest.main()
