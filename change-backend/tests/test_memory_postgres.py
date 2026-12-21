"""PostgreSQL-backed memory tests (pgvector, RLS, triggers).

Local setup (disposable database only, never production):

    docker run -d --name elvyn-pg-test -e POSTGRES_PASSWORD=elvyn_test_pw `
        -p 5433:5432 pgvector/pgvector:pg17
    docker exec elvyn-pg-test psql -U postgres `
        -c "CREATE DATABASE elvyn_memory_test;"
    docker exec elvyn-pg-test psql -U postgres -d elvyn_memory_test `
        -c "CREATE SCHEMA IF NOT EXISTS auth; CREATE TABLE IF NOT EXISTS auth.users(id uuid PRIMARY KEY);"
    $env:SUPABASE_DB_URL = 'postgresql://postgres:elvyn_test_pw@127.0.0.1:5433/elvyn_memory_test'
    alembic upgrade head   # from change-backend; verify the 127.0.0.1 target first
    $env:MEMORY_TEST_DATABASE_URL = 'postgresql://postgres:elvyn_test_pw@127.0.0.1:5433/elvyn_memory_test'
    python -m pytest tests/test_memory_postgres.py -m postgres_integration -q -p no:cacheprovider

The auth.users stub satisfies one Supabase-only FK migration; the FK itself
is absent at head, matching production drift. The database name must
contain "test" or every test fails closed.
"""

import asyncio
import os
import unittest
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


TEST_DATABASE_URL = os.getenv("MEMORY_TEST_DATABASE_URL")
if TEST_DATABASE_URL:
    parsed_test_url = make_url(TEST_DATABASE_URL)
    if parsed_test_url.drivername in {"postgres", "postgresql"}:
        parsed_test_url = parsed_test_url.set(drivername="postgresql+asyncpg")
    TEST_DATABASE_URL = parsed_test_url.render_as_string(hide_password=False)
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL
TEST_DATABASE_NAME = (
    make_url(TEST_DATABASE_URL).database if TEST_DATABASE_URL else None
)
EMBEDDING = [1.0] + [0.0] * 767


async def _as_user(db_or_conn, user_id):
    """Declare RLS identity. Required on every transaction touching user tables."""
    await db_or_conn.execute(
        text("SELECT set_config('app.current_user_id', :u, true)"),
        {"u": str(user_id)},
    )


@unittest.skipUnless(
    TEST_DATABASE_URL,
    "Set MEMORY_TEST_DATABASE_URL to a disposable, migrated PostgreSQL test database",
)
@pytest.mark.postgres_integration
class MemoryPostgresIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        if not TEST_DATABASE_NAME or "test" not in TEST_DATABASE_NAME.lower():
            self.fail(
                "MEMORY_TEST_DATABASE_URL must target a database whose name contains 'test'"
            )

        self.engine = create_async_engine(
            TEST_DATABASE_URL,
            connect_args={"statement_cache_size": 0},
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.user_id = uuid.uuid4()
        self.source_id = uuid.uuid4()

        async with self.engine.begin() as conn:
            database_name = await conn.scalar(text("SELECT current_database()"))
            if "test" not in database_name.lower():
                self.fail("Refusing to write to a database not named as a test database")
            await _as_user(conn, self.user_id)
            await conn.execute(
                text(
                    "INSERT INTO users (id, personal_memory_enabled, "
                    "ai_processing_enabled, dnd_bypass_enabled) "
                    "VALUES (:id, true, true, false)"
                ),
                {"id": self.user_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO feature_entitlements "
                    "(id, user_id, ai_enabled, brain_dump_enabled, premium) "
                    "VALUES (:id, :user_id, true, true, false)"
                ),
                {"id": uuid.uuid4(), "user_id": self.user_id},
            )

    async def asyncTearDown(self):
        if not hasattr(self, "engine"):
            return
        async with self.engine.begin() as conn:
            await _as_user(conn, self.user_id)
            await conn.execute(
                text("DELETE FROM memory_chunks WHERE user_id = :user_id"),
                {"user_id": self.user_id},
            )
            await conn.execute(
                text("DELETE FROM memory_index_attempts WHERE user_id = :user_id"),
                {"user_id": self.user_id},
            )
            await conn.execute(
                text("DELETE FROM checkins WHERE user_id = :user_id"),
                {"user_id": self.user_id},
            )
            await conn.execute(
                text("DELETE FROM brain_dumps WHERE user_id = :user_id"),
                {"user_id": self.user_id},
            )
            await conn.execute(
                text("DELETE FROM users WHERE id = :user_id"),
                {"user_id": self.user_id},
            )
        await self.engine.dispose()

    async def add_brain_dump(self, content: str) -> None:
        async with self.engine.begin() as conn:
            await _as_user(conn, self.user_id)
            await conn.execute(
                text(
                    "INSERT INTO brain_dumps (id, user_id, content) "
                    "VALUES (:id, :user_id, :content)"
                ),
                {
                    "id": self.source_id,
                    "user_id": self.user_id,
                    "content": content,
                },
            )

    async def add_checkin(self, goal: str, reflection: str, ai_summary: str) -> None:
        async with self.engine.begin() as conn:
            await _as_user(conn, self.user_id)
            await conn.execute(
                text(
                    "INSERT INTO checkins "
                    "(id, user_id, type, goal_today, reflection, ai_summary) "
                    "VALUES (:id, :user_id, 'evening', :goal, :reflection, :summary)"
                ),
                {
                    "id": self.source_id,
                    "user_id": self.user_id,
                    "goal": goal,
                    "reflection": reflection,
                    "summary": ai_summary,
                },
            )

    async def index(self, source_type: str = "brain_dump") -> int:
        from app.memory.indexer import index_source

        async with self.sessions() as db:
            await _as_user(db, self.user_id)
            return await index_source(
                db,
                source_type=source_type,
                source_id=self.source_id,
                user_id=self.user_id,
            )

    async def memory_rows(self) -> list[dict]:
        async with self.engine.begin() as conn:
            await _as_user(conn, self.user_id)
            rows = (
                await conn.execute(
                    text(
                        "SELECT content, content_hash, embedding_dim "
                        "FROM memory_chunks WHERE user_id = :user_id "
                        "AND source_id = :source_id ORDER BY chunk_index"
                    ),
                    {"user_id": self.user_id, "source_id": self.source_id},
                )
            ).mappings()
            return [dict(row) for row in rows]

    async def test_concurrent_indexing_keeps_one_correct_chunk(self):
        from app.memory import indexer

        await self.add_brain_dump("One concurrent source")
        both_embedding_calls_started = asyncio.Event()
        release_embeddings = asyncio.Event()
        call_count = 0

        async def mock_embedding(contents, *, task_type):
            nonlocal call_count
            self.assertEqual(contents, ["One concurrent source"])
            self.assertEqual(task_type, "RETRIEVAL_DOCUMENT")
            call_count += 1
            if call_count == 2:
                both_embedding_calls_started.set()
            await release_embeddings.wait()
            return [EMBEDDING]

        with patch.object(indexer, "embed_texts", side_effect=mock_embedding):
            indexing = [
                asyncio.create_task(self.index()),
                asyncio.create_task(self.index()),
            ]
            try:
                await asyncio.wait_for(both_embedding_calls_started.wait(), timeout=10)
            finally:
                release_embeddings.set()
            counts = await asyncio.gather(*indexing)

        self.assertEqual(call_count, 2)
        self.assertEqual(sum(counts), 2)
        rows = await self.memory_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["content"], "One concurrent source")
        self.assertEqual(rows[0]["embedding_dim"], 768)

    async def test_delete_during_embedding_does_not_resurrect_chunks(self):
        from app.memory import indexer

        await self.add_brain_dump("Delete while the embedding request is in flight")
        embedding_started = asyncio.Event()
        release_embedding = asyncio.Event()

        async def mock_embedding(contents, *, task_type):
            self.assertEqual(task_type, "RETRIEVAL_DOCUMENT")
            embedding_started.set()
            await release_embedding.wait()
            return [EMBEDDING]

        with patch.object(indexer, "embed_texts", side_effect=mock_embedding):
            async with self.sessions() as db:
                await _as_user(db, self.user_id)
                indexing = asyncio.create_task(
                    indexer.index_source(
                        db,
                        source_type="brain_dump",
                        source_id=self.source_id,
                        user_id=self.user_id,
                    )
                )
                await asyncio.wait_for(embedding_started.wait(), timeout=10)
                async with self.engine.begin() as conn:
                    await _as_user(conn, self.user_id)
                    await conn.execute(
                        text("DELETE FROM brain_dumps WHERE id = :source_id"),
                        {"source_id": self.source_id},
                    )
                release_embedding.set()
                await indexing

        rows = await self.memory_rows()
        self.assertEqual(rows, [])
        async with self.engine.begin() as conn:
            await _as_user(conn, self.user_id)
            source_exists = await conn.scalar(
                text("SELECT EXISTS (SELECT 1 FROM brain_dumps WHERE id = :id)"),
                {"id": self.source_id},
            )
        self.assertFalse(source_exists)

    async def test_edited_checkin_is_reconciled_without_ai_summary(self):
        from app.memory import indexer

        await self.add_checkin(
            "Old goal",
            "Old reflection",
            "This AI-generated summary must never be indexed",
        )
        embedding_started = asyncio.Event()
        release_first_embedding = asyncio.Event()
        embedding_inputs: list[list[str]] = []

        async def mock_embedding(contents, *, task_type):
            self.assertEqual(task_type, "RETRIEVAL_DOCUMENT")
            embedding_inputs.append(contents)
            if len(embedding_inputs) == 1:
                embedding_started.set()
                await release_first_embedding.wait()
            return [EMBEDDING for _ in contents]

        with patch.object(indexer, "embed_texts", side_effect=mock_embedding):
            async with self.sessions() as db:
                await _as_user(db, self.user_id)
                initial_index = asyncio.create_task(
                    indexer.index_source(
                        db,
                        source_type="check_in",
                        source_id=self.source_id,
                        user_id=self.user_id,
                    )
                )
                await asyncio.wait_for(embedding_started.wait(), timeout=10)
                async with self.engine.begin() as conn:
                    await _as_user(conn, self.user_id)
                    await conn.execute(
                        text(
                            "UPDATE checkins SET goal_today = :goal, "
                            "reflection = :reflection WHERE id = :source_id"
                        ),
                        {
                            "goal": "New goal",
                            "reflection": "New reflection",
                            "source_id": self.source_id,
                        },
                    )
                release_first_embedding.set()
                await initial_index

            await self.index(source_type="check_in")

        rows = await self.memory_rows()
        self.assertTrue(rows)
        indexed_text = "\n".join(row["content"] for row in rows)
        self.assertIn("New goal", indexed_text)
        self.assertIn("New reflection", indexed_text)
        self.assertNotIn("Old goal", indexed_text)
        self.assertNotIn("Old reflection", indexed_text)
        self.assertNotIn("AI-generated summary", indexed_text)
        self.assertGreaterEqual(len(embedding_inputs), 2)

    async def test_ai_opt_out_purges_existing_and_blocks_new_chunks(self):
        from app.memory import indexer

        await self.add_brain_dump("User opted out")
        with patch.object(
            indexer,
            "embed_texts",
            new=AsyncMock(return_value=[EMBEDDING]),
        ):
            await self.index()
            self.assertEqual(len(await self.memory_rows()), 1)

            async with self.engine.begin() as conn:
                await _as_user(conn, self.user_id)
                await conn.execute(
                    text(
                        "UPDATE feature_entitlements SET ai_enabled = false "
                        "WHERE user_id = :user_id"
                    ),
                    {"user_id": self.user_id},
                )
            self.assertEqual(await self.memory_rows(), [])
            await self.index()
            self.assertEqual(await self.memory_rows(), [])

    async def test_failed_old_source_does_not_starve_unattempted_source(self):
        from app.db_context import RLSAwareSession, maintenance_job
        from app.memory import indexer

        source_ids = [uuid.uuid4(), uuid.uuid4()]
        for source_id in source_ids:
            async with self.engine.begin() as conn:
                await _as_user(conn, self.user_id)
                await conn.execute(
                    text(
                        "INSERT INTO brain_dumps (id, user_id, content) "
                        "VALUES (:id, :user_id, :content)"
                    ),
                    {
                        "id": source_id,
                        "user_id": self.user_id,
                        "content": "A synthetic source used to verify retry fairness.",
                    },
                )
            await asyncio.sleep(0.01)

        attempted = []

        async def fail_indexing(db, *, source_type, source_id, user_id):
            attempted.append(source_id)
            raise RuntimeError("synthetic embedding failure")

        maintenance_sessions = async_sessionmaker(
            self.engine, expire_on_commit=False, class_=RLSAwareSession
        )
        with patch.object(indexer, "index_source", side_effect=fail_indexing):
            async with maintenance_sessions() as db:
                async with maintenance_job(
                    db, "app.memory.tasks.sweep_memory_index_job"
                ):
                    first_result = await indexer.sweep_memory_index(db, limit=1)
                    second_result = await indexer.sweep_memory_index(db, limit=1)

        self.assertEqual(first_result["failed"], 1)
        self.assertEqual(second_result["failed"], 1)
        self.assertEqual(attempted, source_ids)

    async def test_redis_outage_recovery_end_to_end(self):
        """Scenario 5: a Brain Dump saved while Redis publication fails is
        stored unindexed, recovered exactly once by the sweep, retrievable
        in AI chat, and purged when personal memory is disabled."""
        from redis.exceptions import ResponseError

        from app.braindump.schemas import BrainDumpCreate
        from app.braindump.service import (
            create_brain_dump,
            get_brain_dumps_for_user,
        )
        from app.db_context import RLSAwareSession, maintenance_job
        from app.memory import indexer
        from app.memory import retrieval as retrieval_module
        from app.memory import tasks as memory_tasks
        from app.memory.policy import set_personal_memory
        from app.memory.retrieval import retrieve_memories

        content = (
            "The lighthouse keeper rows out every dawn to check the harbor lines."
        )

        # 1. Save while Redis publication fails with the December quota error.
        outage = ResponseError(
            "max requests limit exceeded. Limit: 500000, Usage: 500000."
        )
        with patch.object(
            memory_tasks.index_memory_source_job, "delay", side_effect=outage
        ) as mock_delay:
            async with self.sessions() as db:
                await _as_user(db, self.user_id)
                dump = await create_brain_dump(
                    db,
                    BrainDumpCreate(content=content, source="text"),
                    self.user_id,
                )
            # The enqueue runs on a fire-and-forget thread; wait for it to
            # fail under the mock (bounded; exits on first publish attempt).
            for _ in range(200):
                if mock_delay.called:
                    break
                await asyncio.sleep(0.05)
            self.assertTrue(mock_delay.called)
        self.source_id = dump.id

        # 2. The Brain Dump remains stored.
        async with self.sessions() as db:
            await _as_user(db, self.user_id)
            dumps = await get_brain_dumps_for_user(db, self.user_id)
        self.assertEqual([d.id for d in dumps], [dump.id])

        # 3. It is initially absent from the memory index.
        self.assertEqual(await self.memory_rows(), [])

        # 4-5. Background processing restored: run the sweep exactly as the
        # Beat job does (maintenance session + job stamp).
        async def run_sweep():
            calls = []

            async def fake_embed(contents, *, task_type):
                self.assertEqual(task_type, "RETRIEVAL_DOCUMENT")
                calls.append(list(contents))
                return [EMBEDDING for _ in contents]

            sessions = async_sessionmaker(
                self.engine, expire_on_commit=False, class_=RLSAwareSession
            )
            with patch.object(indexer, "embed_texts", side_effect=fake_embed):
                async with sessions() as db:
                    async with maintenance_job(
                        db, "app.memory.tasks.sweep_memory_index_job"
                    ):
                        stats = await indexer.sweep_memory_index(db)
            return stats, calls

        stats, calls = await run_sweep()
        self.assertEqual(stats["indexed"], 1)
        self.assertEqual(stats["failed"], 0)
        self.assertEqual(calls, [[content]])

        # 6. Indexed exactly once, with its attempt recorded; a second sweep
        # embeds nothing and creates no duplicates.
        rows = await self.memory_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["content"], content)
        self.assertEqual(rows[0]["embedding_dim"], 768)
        async with self.engine.begin() as conn:
            await _as_user(conn, self.user_id)
            attempt = (
                await conn.execute(
                    text(
                        "SELECT attempts, last_error FROM memory_index_attempts "
                        "WHERE user_id = :u AND source_id = :s"
                    ),
                    {"u": self.user_id, "s": self.source_id},
                )
            ).mappings().first()
        self.assertEqual(attempt["attempts"], 1)
        self.assertIsNone(attempt["last_error"])
        stats2, calls2 = await run_sweep()
        self.assertEqual(stats2["indexed"], 0)
        self.assertEqual(calls2, [])
        self.assertEqual(len(await self.memory_rows()), 1)

        # 7. AI chat retrieves it through the exact chat-path function.
        async def fake_query_embed(contents, *, task_type):
            self.assertEqual(task_type, "RETRIEVAL_QUERY")
            return [EMBEDDING for _ in contents]

        with patch.object(
            retrieval_module, "embed_texts", side_effect=fake_query_embed
        ):
            async with self.sessions() as db:
                await _as_user(db, self.user_id)
                result = await retrieve_memories(
                    db,
                    user_id=self.user_id,
                    question="What did I capture about the lighthouse keeper?",
                    intent="recall",
                )
        self.assertEqual(result.state, "found")
        self.assertEqual(result.mode, "vector")
        self.assertEqual(
            [(m.source_type, m.source_id) for m in result.memories],
            [("brain_dump", str(dump.id))],
        )

        # 8. Disabling personal memory purges derived chunks, keeps the source.
        # NOTE: the users_purge_memory_on_memory_disable trigger purges on
        # the flag UPDATE, so by the time the app-level DELETE runs there is
        # nothing left for it to count (purged reports 0). End state is the
        # contract: chunks gone, source kept.
        async with self.sessions() as db:
            await _as_user(db, self.user_id)
            outcome = await set_personal_memory(db, self.user_id, False)
        self.assertFalse(outcome["enabled"])
        self.assertEqual(await self.memory_rows(), [])
        async with self.sessions() as db:
            await _as_user(db, self.user_id)
            dumps = await get_brain_dumps_for_user(db, self.user_id)
        self.assertEqual([d.id for d in dumps], [dump.id])

    async def test_runner_lock_skip_and_sequential_idempotency(self):
        """Runner skips while the sweep lock is held elsewhere; two
        sequential runs embed once and never duplicate chunks.

        NOTE: overlapping runner *tasks* in one loop deadlock on this
        Windows dev box (two fresh asyncpg engines + dispose in a single
        Proactor loop), so true overlap is modelled the way production
        sees it: the lock held on a separate connection while the runner
        runs. Production runners are separate cron processes.
        """
        import app.database
        from sqlalchemy import text
        from sqlalchemy.engine import make_url

        from app.memory import indexer
        from app.memory.sweep_runner import LOCK_ID, run_sweep_once

        # Fail closed: the runner resolves its database from the already
        # imported app engine binding, so prove it is the local test DB
        # (these suites must run per-file; never against shared data).
        bound = make_url(app.database.DATABASE_URL)
        self.assertIn("test", (bound.database or "").lower())
        self.assertIn(bound.host, {"127.0.0.1", "localhost"})

        await self.add_brain_dump("Runner lock source")
        embed_calls = []

        async def counting_embedding(contents, *, task_type):
            embed_calls.append(list(contents))
            return [EMBEDDING for _ in contents]

        with (
            patch.object(indexer, "embed_texts", side_effect=counting_embedding),
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
        ):
            # Lock held on a separate connection: the runner must skip
            # without embedding anything.
            async with self.sessions() as db:
                await db.execute(
                    text("SELECT pg_advisory_lock(:id)"), {"id": LOCK_ID}
                )
                try:
                    skipped = await asyncio.wait_for(
                        run_sweep_once(limit=50), timeout=60
                    )
                finally:
                    await db.execute(
                        text("SELECT pg_advisory_unlock(:id)"), {"id": LOCK_ID}
                    )
            self.assertEqual(skipped["status"], "skipped_locked")
            self.assertEqual(embed_calls, [])

            first = await asyncio.wait_for(run_sweep_once(limit=50), timeout=120)
            self.assertEqual(first["status"], "ok")
            self.assertEqual(first["indexed"], 1)

            second = await asyncio.wait_for(run_sweep_once(limit=50), timeout=120)
            self.assertEqual(second["status"], "ok")
            self.assertEqual(second["indexed"], 0)

        self.assertEqual(len(embed_calls), 1)
        rows = await self.memory_rows()
        self.assertEqual(len(rows), 1)


if __name__ == "__main__":
    unittest.main()
