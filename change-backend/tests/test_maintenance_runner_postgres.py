"""PostgreSQL integration tests for the unified maintenance runner.

Runs run_maintenance() against a disposable, migrated PostgreSQL test
database: real advisory locks, real commits, real maintenance/RLS
context. Fully mocked unit coverage lives in test_maintenance_runner.py.

Local setup (disposable database only, never production):

    docker run -d --name elvyn-pg-test -e POSTGRES_PASSWORD=elvyn_test_pw `
        -p 5433:5432 pgvector/pgvector:pg17
    docker exec elvyn-pg-test psql -U postgres `
        -c "CREATE DATABASE elvyn_maintenance_test;"
    docker exec elvyn-pg-test psql -U postgres -d elvyn_maintenance_test `
        -c "CREATE SCHEMA IF NOT EXISTS auth; CREATE TABLE IF NOT EXISTS auth.users(id uuid PRIMARY KEY);"
    $env:SUPABASE_DB_URL = 'postgresql://postgres:elvyn_test_pw@127.0.0.1:5433/elvyn_maintenance_test'
    alembic upgrade head   # from change-backend; verify the 127.0.0.1 target first
    $env:MAINTENANCE_TEST_DATABASE_URL = 'postgresql://postgres:elvyn_test_pw@127.0.0.1:5433/elvyn_maintenance_test'
    python -m pytest tests/test_maintenance_runner_postgres.py -m postgres_integration -q -p no:cacheprovider

MAINTENANCE_TEST_DATABASE_URL falls back to MEMORY_TEST_DATABASE_URL so one
disposable database can serve both suites. Run postgres suites per-file:
each module binds app.database to its own DATABASE_URL at import. The
database name must contain "test" or every test fails closed.
"""

import asyncio
import json
import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


TEST_DATABASE_URL = os.getenv("MAINTENANCE_TEST_DATABASE_URL") or os.getenv(
    "MEMORY_TEST_DATABASE_URL"
)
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
    "Set MAINTENANCE_TEST_DATABASE_URL to a disposable, migrated PostgreSQL test database",
)
@pytest.mark.postgres_integration
class MaintenanceRunnerPostgresTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        if not TEST_DATABASE_NAME or "test" not in TEST_DATABASE_NAME.lower():
            self.fail(
                "MAINTENANCE_TEST_DATABASE_URL must target a database whose name contains 'test'"
            )

        self.engine = create_async_engine(
            TEST_DATABASE_URL,
            connect_args={"statement_cache_size": 0},
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.user_id = uuid.uuid4()
        self.user_ids = [self.user_id]

        async with self.engine.begin() as conn:
            database_name = await conn.scalar(text("SELECT current_database()"))
            if "test" not in database_name.lower():
                self.fail("Refusing to write to a database not named as a test database")
        await self._add_user(self.user_id)

    async def _add_user(self, user_id):
        async with self.engine.begin() as conn:
            await _as_user(conn, user_id)
            await conn.execute(
                text(
                    "INSERT INTO users (id, personal_memory_enabled, "
                    "ai_processing_enabled, dnd_bypass_enabled) "
                    "VALUES (:id, true, true, false)"
                ),
                {"id": user_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO feature_entitlements "
                    "(id, user_id, ai_enabled, brain_dump_enabled, premium) "
                    "VALUES (:id, :user_id, true, true, false)"
                ),
                {"id": uuid.uuid4(), "user_id": user_id},
            )

    async def _add_second_user(self):
        user_id = uuid.uuid4()
        self.user_ids.append(user_id)
        await self._add_user(user_id)
        return user_id

    async def asyncTearDown(self):
        if not hasattr(self, "engine"):
            return
        user_tables = (
            "memory_chunks",
            "memory_index_attempts",
            "task_events",
            "task_event_outbox",
            "tasks",
            "task_series",
            "checkins",
            "brain_dumps",
            "feature_entitlements",
        )
        async with self.engine.begin() as conn:
            for user_id in self.user_ids:
                await _as_user(conn, user_id)
                for table in user_tables:
                    await conn.execute(
                        text(f"DELETE FROM {table} WHERE user_id = :user_id"),
                        {"user_id": user_id},
                    )
                await conn.execute(
                    text("DELETE FROM users WHERE id = :user_id"),
                    {"user_id": user_id},
                )
        await self.engine.dispose()

    async def add_brain_dump(self, content, *, user_id=None, source_id=None):
        user_id = user_id or self.user_id
        source_id = source_id or uuid.uuid4()
        async with self.engine.begin() as conn:
            await _as_user(conn, user_id)
            await conn.execute(
                text(
                    "INSERT INTO brain_dumps (id, user_id, content) "
                    "VALUES (:id, :user_id, :content)"
                ),
                {"id": source_id, "user_id": user_id, "content": content},
            )
        return source_id

    async def add_daily_series(self, *, user_id=None, start_date=None):
        import app.braindump.models  # noqa: F401 - registers brain_dumps for Task FKs
        from app.tasks.models import TaskSeries

        user_id = user_id or self.user_id
        if start_date is None:
            start_date = datetime.now(ZoneInfo("Africa/Lagos")).date()
        async with self.sessions() as db:
            await _as_user(db, user_id)
            series = TaskSeries(
                user_id=user_id,
                title="Daily test series",
                priority="medium",
                frequency="daily",
                interval=1,
                days_of_week=[],
                start_date=start_date,
                local_time=None,
                timezone="Africa/Lagos",
                is_active=True,
            )
            db.add(series)
            await db.commit()
            return series.id

    async def add_task(self, **fields):
        import app.braindump.models  # noqa: F401 - registers brain_dumps for Task FKs
        from app.tasks.models import PriorityEnum, StatusEnum, Task

        fields.setdefault("user_id", self.user_id)
        fields.setdefault("title", "Test task")
        fields.setdefault("priority", PriorityEnum.medium)
        fields.setdefault("status", StatusEnum.pending)
        async with self.sessions() as db:
            await _as_user(db, fields["user_id"])
            task = Task(**fields)
            db.add(task)
            await db.commit()
            return task.id

    async def add_outbox_event(
        self, *, task_id, user_id=None, event_type="created", metadata=None
    ):
        user_id = user_id or self.user_id
        event_id = uuid.uuid4()
        async with self.engine.begin() as conn:
            await _as_user(conn, user_id)
            await conn.execute(
                text(
                    "INSERT INTO task_event_outbox "
                    "(id, task_id, user_id, event_type, occurred_at, event_metadata) "
                    "VALUES (:id, :task_id, :user_id, :event_type, "
                    ":occurred_at, CAST(:metadata AS jsonb))"
                ),
                {
                    "id": event_id,
                    "task_id": task_id,
                    "user_id": user_id,
                    "event_type": event_type,
                    "occurred_at": datetime.now(timezone.utc),
                    "metadata": json.dumps(metadata or {}),
                },
            )
        return event_id

    async def count(self, table, where="", params=None, user_id=None):
        async with self.engine.begin() as conn:
            await _as_user(conn, user_id or self.user_id)
            return await conn.scalar(
                text(f"SELECT COUNT(*) FROM {table} {where}"), params or {}
            )

    async def run_runner(self, **kwargs):
        """Run the unified runner the way cron does, with embeddings stubbed.

        Returns (result, embed_calls). Fails closed unless the runner is
        bound to a local test database.
        """
        import app.database
        from app import maintenance_runner
        from app.memory import indexer

        bound = make_url(app.database.DATABASE_URL)
        if "test" not in (bound.database or "").lower():
            self.fail("Refusing to run: runner is not bound to a test database")
        if bound.host not in {"127.0.0.1", "localhost"}:
            self.fail("Refusing to run: runner is not bound to a local database")

        embed_calls = []

        async def fake_embed(contents, *, task_type):
            embed_calls.append((task_type, list(contents)))
            return [EMBEDDING for _ in contents]

        with (
            patch.object(indexer, "embed_texts", side_effect=fake_embed),
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
        ):
            result = await asyncio.wait_for(
                maintenance_runner.run_maintenance(**kwargs), timeout=180
            )
        return result, embed_calls

    async def test_full_run_executes_all_four_operations(self):
        other_user = await self._add_second_user()
        await self.add_brain_dump("Runner full-run source one")
        await self.add_brain_dump("Runner full-run source two", user_id=other_user)
        await self.add_daily_series()
        overdue_id = await self.add_task(
            title="Overdue task",
            due_date=datetime.now(timezone.utc) - timedelta(days=1),
        )
        await self.add_outbox_event(task_id=overdue_id)

        result, embed_calls = await self.run_runner()

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["failed_operations"], [])
        ops = result["operations"]
        # Both users' dumps are indexed: the maintenance context is cross-user.
        self.assertEqual(ops["memory_sweep"]["indexed"], 2)
        self.assertEqual(ops["memory_sweep"]["failed"], 0)
        # A daily series fills the 30-day horizon window: 31 occurrences.
        self.assertEqual(ops["recurring"]["created_series"], 31)
        self.assertEqual(ops["recurring"]["created_legacy"], 0)
        self.assertEqual(ops["overdue"]["logged"], 1)
        # Seeded outbox row + CREATED events + OVERDUE event, all delivered
        # by the outbox operation that runs after the producers.
        self.assertEqual(
            ops["outbox"]["delivered"],
            1 + ops["recurring"]["created_series"] + ops["overdue"]["logged"],
        )
        # Outbox drained into the append-only log with ids preserved.
        self.assertEqual(await self.count("task_event_outbox"), 0)
        self.assertEqual(
            await self.count("task_events"), ops["outbox"]["delivered"]
        )
        self.assertEqual(
            await self.count(
                "tasks", "WHERE user_id = :u", {"u": self.user_id}
            ),
            1 + 31,  # seeded overdue task + generated occurrences
        )
        for user_id in (self.user_id, other_user):
            self.assertEqual(
                await self.count(
                    "memory_chunks", "WHERE user_id = :u", {"u": user_id}
                ),
                1,
            )
        embedded = [c for task_type, cs in embed_calls for c in cs]
        self.assertEqual(len(embedded), 2)
        self.assertTrue(
            all(task_type == "RETRIEVAL_DOCUMENT" for task_type, _ in embed_calls)
        )

    async def test_two_consecutive_runs_are_idempotent(self):
        await self.add_brain_dump("Idempotency source")
        await self.add_daily_series()
        await self.add_task(
            title="Overdue task",
            due_date=datetime.now(timezone.utc) - timedelta(days=1),
        )

        first, _ = await self.run_runner()
        self.assertEqual(first["status"], "ok")
        second, second_embeds = await self.run_runner()

        self.assertEqual(second["status"], "ok")
        ops = second["operations"]
        self.assertEqual(ops["memory_sweep"]["indexed"], 0)
        self.assertEqual(ops["recurring"]["created_series"], 0)
        self.assertEqual(ops["recurring"]["created_legacy"], 0)
        self.assertEqual(ops["overdue"]["logged"], 0)
        self.assertEqual(ops["outbox"]["delivered"], 0)
        self.assertEqual(second_embeds, [])
        # No duplicates anywhere.
        self.assertEqual(await self.count("memory_chunks"), 1)
        self.assertEqual(await self.count("tasks"), 1 + 31)

    async def test_lock_contention_skips_safely(self):
        """A runner that finds the unified lock held exits skipped_locked
        without embedding or writing anything; the next run recovers.

        NOTE: true overlap (two runner tasks in one loop) deadlocks on
        this Windows dev box, so contention is modelled the way production
        sees it: the lock held on a separate connection while the runner
        runs. Production runners are separate cron processes.
        """
        from app.maintenance_runner import LOCK_ID

        await self.add_brain_dump("Contention source")
        async with self.sessions() as db:
            await db.execute(
                text("SELECT pg_advisory_lock(:id)"), {"id": LOCK_ID}
            )
            try:
                result, embed_calls = await self.run_runner()
            finally:
                await db.execute(
                    text("SELECT pg_advisory_unlock(:id)"), {"id": LOCK_ID}
                )
        self.assertEqual(result["status"], "skipped_locked")
        self.assertNotIn("operations", result)
        self.assertEqual(embed_calls, [])
        self.assertEqual(await self.count("memory_chunks"), 0)

        recovered, _ = await self.run_runner()
        self.assertEqual(recovered["status"], "ok")
        self.assertEqual(recovered["operations"]["memory_sweep"]["indexed"], 1)

    async def test_one_operation_failure_does_not_roll_back_others(self):
        from app import maintenance_runner

        await self.add_brain_dump("Isolation source")
        with patch.object(
            maintenance_runner,
            "run_recurring_maintenance",
            new=AsyncMock(side_effect=RuntimeError("synthetic recurring failure")),
        ):
            result, _ = await self.run_runner()

        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["failed_operations"], ["recurring"])
        self.assertEqual(result["operations"]["memory_sweep"]["status"], "ok")
        self.assertEqual(result["operations"]["memory_sweep"]["indexed"], 1)
        self.assertEqual(result["operations"]["overdue"]["status"], "ok")
        self.assertEqual(result["operations"]["outbox"]["status"], "ok")
        # The successful sweep committed despite the later failure.
        self.assertEqual(await self.count("memory_chunks"), 1)

    async def test_redis_outage_source_recovered_by_unified_runner(self):
        """Section 3 regression: a Brain Dump saved while Redis publication
        fails with the December quota error is stored, then indexed exactly
        once by the unified runner, and retrievable through chat retrieval.
        """
        from redis.exceptions import ResponseError

        from app.braindump.schemas import BrainDumpCreate
        from app.braindump.service import (
            create_brain_dump,
            get_brain_dumps_for_user,
        )
        from app.memory import retrieval as retrieval_module
        from app.memory import tasks as memory_tasks
        from app.memory.retrieval import retrieve_memories

        content = "The harbor master logs every tide before sunrise."

        # 1. Save while Redis publication fails with the quota error.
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

        # 2-3. The Brain Dump remains stored but unindexed.
        async with self.sessions() as db:
            await _as_user(db, self.user_id)
            dumps = await get_brain_dumps_for_user(db, self.user_id)
        self.assertEqual([d.id for d in dumps], [dump.id])
        self.assertEqual(await self.count("memory_chunks"), 0)

        # 4-5. The unified runner indexes it exactly once; a second run
        # embeds nothing and creates no duplicates.
        result, _ = await self.run_runner()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["operations"]["memory_sweep"]["indexed"], 1)
        self.assertEqual(await self.count("memory_chunks"), 1)
        second, second_embeds = await self.run_runner()
        self.assertEqual(second["operations"]["memory_sweep"]["indexed"], 0)
        self.assertEqual(second_embeds, [])
        self.assertEqual(await self.count("memory_chunks"), 1)

        # 6. AI chat retrieves it through the exact chat-path function.
        async def fake_query_embed(contents, *, task_type):
            self.assertEqual(task_type, "RETRIEVAL_QUERY")
            return [EMBEDDING for _ in contents]

        with patch.object(
            retrieval_module, "embed_texts", side_effect=fake_query_embed
        ):
            async with self.sessions() as db:
                await _as_user(db, self.user_id)
                found = await retrieve_memories(
                    db,
                    user_id=self.user_id,
                    question="What did I capture about the harbor?",
                    intent="recall",
                )
        self.assertEqual(found.state, "found")
        self.assertEqual(
            [(m.source_type, m.source_id) for m in found.memories],
            [("brain_dump", str(dump.id))],
        )

    async def test_legacy_recurring_path_generates_next_occurrence(self):
        from app.tasks.models import StatusEnum

        two_days_ago = datetime.now(timezone.utc) - timedelta(days=2)
        legacy_id = await self.add_task(
            title="Legacy daily task",
            status=StatusEnum.completed,
            completed_at=two_days_ago,
            recurrence="daily",
            series_id=None,
            recurrence_processed=False,
            due_date=two_days_ago,
        )

        result, _ = await self.run_runner()

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["operations"]["recurring"]["created_legacy"], 1)
        async with self.engine.begin() as conn:
            await _as_user(conn, self.user_id)
            processed = await conn.scalar(
                text("SELECT recurrence_processed FROM tasks WHERE id = :id"),
                {"id": legacy_id},
            )
            self.assertTrue(processed)
            follow_ups = (
                await conn.execute(
                    text(
                        "SELECT status, due_date, recurrence FROM tasks "
                        "WHERE user_id = :u AND id != :id"
                    ),
                    {"u": self.user_id, "id": legacy_id},
                )
            ).mappings().all()
        self.assertEqual(len(follow_ups), 1)
        self.assertEqual(str(follow_ups[0]["status"]), "pending")
        self.assertEqual(follow_ups[0]["recurrence"], "daily")
        self.assertEqual(
            follow_ups[0]["due_date"] - two_days_ago, timedelta(days=1)
        )

        # The chain advances one step per run: nothing more is due yet.
        second, _ = await self.run_runner()
        self.assertEqual(second["operations"]["recurring"]["created_legacy"], 0)

    async def test_cli_entrypoint_runs_and_exits_cleanly(self):
        """The documented cron command works end to end against the test DB."""
        import subprocess
        import sys
        from pathlib import Path

        if "test" not in (TEST_DATABASE_NAME or "").lower():
            self.fail("Refusing to run: CLI test is not bound to a test database")
        backend_dir = Path(__file__).resolve().parents[1]
        # Task-side seeds only: no embedding happens, so no Gemini call.
        await self.add_daily_series()
        overdue_id = await self.add_task(
            title="CLI overdue task",
            due_date=datetime.now(timezone.utc) - timedelta(days=1),
        )
        await self.add_outbox_event(task_id=overdue_id)

        env = dict(os.environ)
        env["DATABASE_URL"] = TEST_DATABASE_URL
        env["GEMINI_API_KEY"] = "test-key"
        env["PYTHONPATH"] = str(backend_dir)
        proc = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-m", "app.maintenance_runner"],
            capture_output=True,
            text=True,
            timeout=300,
            cwd=backend_dir,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["operations"]["recurring"]["created_series"], 31)
        self.assertEqual(payload["operations"]["overdue"]["logged"], 1)
        self.assertEqual(
            payload["operations"]["outbox"]["delivered"],
            1 + 31 + 1,  # seeded row + CREATED events + OVERDUE event
        )
        self.assertEqual(await self.count("task_event_outbox"), 0)

    async def test_lock_backend_stays_pinned_in_open_transaction(self):
        """Our side of the pooler contract: one backend holds the advisory
        lock for the whole run inside a single open transaction.

        (What the pooler does with that connection is a server property:
        the verified production endpoint is Supabase session mode, which
        pins a server backend per client connection. This test proves the
        runner side: one lock connection, one backend pid from the first
        operation to the last, transaction never committed mid-run.)
        """
        from app import maintenance_runner

        real_sweep = maintenance_runner.sweep_memory_index
        real_outbox = maintenance_runner.deliver_task_event_outbox
        snapshots = []

        async def snap(label):
            async with self.sessions() as db:
                rows = (
                    await db.execute(
                        text(
                            "SELECT l.pid AS pid, a.state AS state "
                            "FROM pg_locks l "
                            "JOIN pg_stat_activity a ON a.pid = l.pid "
                            "WHERE l.locktype = 'advisory' AND l.granted"
                        )
                    )
                ).mappings().all()
                snapshots.append((label, [dict(row) for row in rows]))

        async def sweep_spy(db, *args, **kwargs):
            await snap("sweep")
            return await real_sweep(db, *args, **kwargs)

        async def outbox_spy(db, *args, **kwargs):
            await snap("outbox")
            return await real_outbox(db, *args, **kwargs)

        # No seeds needed: the lock lifecycle is independent of workload,
        # and an empty run makes no embedding calls.
        with (
            patch.object(maintenance_runner, "sweep_memory_index", sweep_spy),
            patch.object(
                maintenance_runner, "deliver_task_event_outbox", outbox_spy
            ),
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
        ):
            result = await asyncio.wait_for(
                maintenance_runner.run_maintenance(), timeout=180
            )
        self.assertEqual(result["status"], "ok")
        self.assertEqual([label for label, _ in snapshots], ["sweep", "outbox"])
        pids = set()
        for label, rows in snapshots:
            self.assertEqual(len(rows), 1, f"expected one lock holder at {label}")
            # Open transaction spanning the run: never committed mid-run.
            self.assertEqual(rows[0]["state"], "idle in transaction")
            pids.add(rows[0]["pid"])
        # Same backend from the first operation to the last: pinned.
        self.assertEqual(len(pids), 1)

    async def test_lock_backend_drop_preserves_work_and_frees_lock(self):
        """Killing the lock backend mid-run must not lose committed work,
        must free the lock, must still report the successful result, and
        must not wedge the next run."""
        from app import maintenance_runner
        from app.memory import indexer

        await self.add_brain_dump("Drop-test source")
        entered = asyncio.Event()
        release = asyncio.Event()
        real_outbox = maintenance_runner.deliver_task_event_outbox

        async def blocking_outbox(db, *args, **kwargs):
            entered.set()
            await asyncio.wait_for(release.wait(), timeout=60)
            return await real_outbox(db, *args, **kwargs)

        async def fake_embed(contents, *, task_type):
            return [EMBEDDING for _ in contents]

        with (
            patch.object(
                maintenance_runner, "deliver_task_event_outbox", blocking_outbox
            ),
            patch.object(indexer, "embed_texts", side_effect=fake_embed),
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
        ):
            run_task = asyncio.create_task(maintenance_runner.run_maintenance())
            await asyncio.wait_for(entered.wait(), timeout=120)
            async with self.sessions() as db:
                pid = await db.scalar(
                    text(
                        "SELECT pid FROM pg_locks "
                        "WHERE locktype = 'advisory' AND granted"
                    )
                )
            self.assertIsNotNone(pid, "expected the runner to hold the lock")
            async with self.sessions() as db:
                terminated = await db.scalar(
                    text("SELECT pg_terminate_backend(:pid)"), {"pid": pid}
                )
            self.assertTrue(terminated)
            release.set()
            try:
                outcome = await asyncio.wait_for(run_task, timeout=120)
            except BaseException as error:  # noqa: BLE001 - documenting behavior
                outcome = error

        # Committed work survives the dropped lock connection.
        self.assertEqual(await self.count("memory_chunks"), 1)
        # Postgres released the session lock with the dead backend.
        async with self.sessions() as db:
            free = await db.scalar(
                text("SELECT pg_try_advisory_lock(:id)"),
                {"id": maintenance_runner.LOCK_ID},
            )
            self.assertTrue(free)
            await db.execute(
                text("SELECT pg_advisory_unlock(:id)"),
                {"id": maintenance_runner.LOCK_ID},
            )
        # The dead lock connection does not fail the committed result.
        self.assertIsInstance(outcome, dict)
        self.assertEqual(outcome["status"], "ok")
        for op_result in outcome["operations"].values():
            self.assertEqual(op_result["status"], "ok")
        # The next run proceeds normally.
        result, _ = await self.run_runner()
        self.assertEqual(result["status"], "ok")

    async def test_runner_disposes_all_engines_after_run(self):
        import app.celery_database as celery_database
        from sqlalchemy.ext.asyncio import AsyncEngine

        from app import maintenance_runner

        real_create = celery_database.create_async_engine
        real_dispose = AsyncEngine.dispose
        created_ids = []
        disposed_ids = []

        def recording_create(*args, **kwargs):
            engine = real_create(*args, **kwargs)
            created_ids.append(id(engine))
            return engine

        async def counting_dispose(self):
            disposed_ids.append(id(self))
            await real_dispose(self)

        with (
            patch.object(
                celery_database,
                "create_async_engine",
                side_effect=recording_create,
            ),
            # Instance attribute is read-only; wrap dispose at class level.
            patch.object(AsyncEngine, "dispose", new=counting_dispose),
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
        ):
            result = await asyncio.wait_for(
                maintenance_runner.run_maintenance(), timeout=180
            )

        self.assertEqual(result["status"], "ok")
        # One lock session plus one session per operation, each disposed once.
        self.assertEqual(len(created_ids), 5)
        self.assertEqual(sorted(disposed_ids), sorted(created_ids))


if __name__ == "__main__":
    unittest.main()
