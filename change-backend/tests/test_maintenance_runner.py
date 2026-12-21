"""Unified maintenance runner: lock, isolation, config, and output contract.

Fully mocked: no PostgreSQL, Redis, Celery, or Gemini interaction.
Postgres behavior coverage lives in test_maintenance_runner_postgres.py.
"""

import contextlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from app import maintenance_runner  # noqa: E402
from app.maintenance_runner import (  # noqa: E402
    MaintenanceRunnerConfigError,
    parse_limit,
    run_maintenance,
)


BACKEND_DIR = Path(__file__).resolve().parents[1]


def _session_with(*, locked):
    db = AsyncMock()
    db.scalar = AsyncMock(return_value=locked)
    db.execute = AsyncMock()
    return db


@contextlib.asynccontextmanager
async def _session_cm(db):
    yield db


class MaintenanceRunnerImportTests(unittest.TestCase):
    def test_fresh_interpreter_imports_no_celery_kombu_or_redis(self):
        probe = (
            "import sys; import app.maintenance_runner; "
            "bad = sorted(set(m.split('.')[0] for m in sys.modules)"
            " & {'celery', 'kombu', 'redis'}); "
            "print('BAD:' + ','.join(bad) if bad else 'CLEAN')"
        )
        env = dict(os.environ)
        env["DATABASE_URL"] = "postgresql+asyncpg://u:p@127.0.0.1:1/db"
        env["PYTHONPATH"] = str(BACKEND_DIR)
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            timeout=180,
            cwd=BACKEND_DIR,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        self.assertIn("CLEAN", proc.stdout)

    def test_lock_id_differs_from_standalone_sweep_runner(self):
        from app.memory.sweep_runner import LOCK_ID as sweep_lock_id

        self.assertNotEqual(maintenance_runner.LOCK_ID, sweep_lock_id)


class MaintenanceRunnerLimitTests(unittest.TestCase):
    def test_sweep_limit_defaults_and_bounds(self):
        kwargs: dict = {
            "name": "SWEEP_LIMIT",
            "default": maintenance_runner.DEFAULT_SWEEP_LIMIT,
            "maximum": maintenance_runner.MAX_SWEEP_LIMIT,
        }
        self.assertEqual(parse_limit(None, **kwargs), 50)
        self.assertEqual(parse_limit("", **kwargs), 50)
        self.assertEqual(parse_limit("25", **kwargs), 25)
        for raw in ("0", "-3", "1001", "abc"):
            with self.subTest(raw=raw), self.assertRaises(
                MaintenanceRunnerConfigError
            ):
                parse_limit(raw, **kwargs)

    def test_outbox_limit_defaults_and_bounds(self):
        kwargs: dict = {
            "name": "OUTBOX_LIMIT",
            "default": maintenance_runner.DEFAULT_OUTBOX_LIMIT,
            "maximum": maintenance_runner.MAX_OUTBOX_LIMIT,
        }
        self.assertEqual(parse_limit(None, **kwargs), 100)
        self.assertEqual(parse_limit("7", **kwargs), 7)
        for raw in ("0", "1001", "banana"):
            with self.subTest(raw=raw), self.assertRaises(
                MaintenanceRunnerConfigError
            ):
                parse_limit(raw, **kwargs)


class MaintenanceRunnerExecutionTests(unittest.IsolatedAsyncioTestCase):
    def _patched(self, lock_db, *, op_results=None):
        op_results = op_results or {}
        sweep = AsyncMock(
            return_value=op_results.get(
                "sweep",
                {"indexed": 2, "failed": 0, "reembedded": 1},
            )
        )
        recurring = AsyncMock(
            return_value=op_results.get(
                "recurring", {"created_series": 3, "created_legacy": 1}
            )
        )
        overdue = AsyncMock(return_value=op_results.get("overdue", 4))
        outbox = AsyncMock(return_value=op_results.get("outbox", 5))

        job_names: list = []
        op_sessions: list = []
        closed: list = []

        def _op_session(job_name):
            job_names.append(job_name)
            db = AsyncMock()
            op_sessions.append(db)

            @contextlib.asynccontextmanager
            async def _cm():
                try:
                    yield db
                finally:
                    closed.append(job_name)

            return _cm()

        lock_closed: list = []

        @contextlib.asynccontextmanager
        async def _lock_cm():
            try:
                yield lock_db
            finally:
                lock_closed.append(True)

        return (
            (
                patch.object(
                    maintenance_runner,
                    "maintenance_db_session",
                    Mock(side_effect=_op_session),
                ),
                patch.object(
                    maintenance_runner,
                    "celery_db_session",
                    Mock(return_value=_lock_cm()),
                ),
                patch.object(maintenance_runner, "sweep_memory_index", sweep),
                patch.object(
                    maintenance_runner, "run_recurring_maintenance", recurring
                ),
                patch.object(
                    maintenance_runner, "record_overdue_events", overdue
                ),
                patch.object(
                    maintenance_runner, "deliver_task_event_outbox", outbox
                ),
                patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
            ),
            {
                "sweep": sweep,
                "recurring": recurring,
                "overdue": overdue,
                "outbox": outbox,
                "job_names": job_names,
                "op_sessions": op_sessions,
                "closed": closed,
                "lock_closed": lock_closed,
            },
        )

    async def test_success_runs_all_operations_with_own_sessions(self):
        lock_db = _session_with(locked=True)
        patches, mocks = self._patched(lock_db)
        with patches[0], patches[1], patches[2], patches[3], patches[
            4
        ], patches[5], patches[6]:
            result = await run_maintenance(sweep_limit=25, outbox_limit=7)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["failed_operations"], [])
        self.assertEqual(
            set(result["operations"]), {"memory_sweep", "recurring", "overdue", "outbox"}
        )
        for op_result in result["operations"].values():
            self.assertEqual(op_result["status"], "ok")
            self.assertGreaterEqual(op_result["duration_seconds"], 0)
        self.assertEqual(result["operations"]["memory_sweep"]["indexed"], 2)
        self.assertEqual(result["operations"]["recurring"]["created_series"], 3)
        self.assertEqual(result["operations"]["overdue"]["logged"], 4)
        self.assertEqual(result["operations"]["outbox"]["delivered"], 5)

        # Each operation ran in the established maintenance/RLS context.
        self.assertEqual(
            mocks["job_names"],
            [
                maintenance_runner.MEMORY_JOB,
                maintenance_runner.RECURRING_JOB,
                maintenance_runner.OVERDUE_JOB,
                maintenance_runner.OUTBOX_JOB,
            ],
        )
        # Independent sessions per operation, all closed, plus the lock session.
        self.assertEqual(len(mocks["op_sessions"]), 4)
        self.assertEqual(len({id(db) for db in mocks["op_sessions"]}), 4)
        self.assertEqual(len(mocks["closed"]), 4)
        self.assertEqual(mocks["lock_closed"], [True])

        mocks["sweep"].assert_awaited_once()
        self.assertEqual(mocks["sweep"].await_args.kwargs["limit"], 25)
        mocks["outbox"].assert_awaited_once()
        self.assertEqual(mocks["outbox"].await_args.kwargs["limit"], 7)
        mocks["recurring"].assert_awaited_once_with(
            mocks["op_sessions"][1],
            horizon_days=maintenance_runner.RECURRING_HORIZON_DAYS,
        )
        statements = [str(call.args[0]) for call in lock_db.execute.await_args_list]
        self.assertTrue(any("pg_advisory_unlock" in s for s in statements))
        self.assertIn(
            "pg_try_advisory_lock", str(lock_db.scalar.await_args.args[0])
        )

    async def test_contention_skips_without_running_operations(self):
        lock_db = _session_with(locked=False)
        patches, mocks = self._patched(lock_db)
        with patches[0], patches[1], patches[2], patches[3], patches[
            4
        ], patches[5], patches[6]:
            result = await run_maintenance()

        self.assertEqual(result["status"], "skipped_locked")
        self.assertNotIn("operations", result)
        mocks["sweep"].assert_not_awaited()
        mocks["recurring"].assert_not_awaited()
        mocks["overdue"].assert_not_awaited()
        mocks["outbox"].assert_not_awaited()
        lock_db.execute.assert_not_awaited()
        self.assertEqual(mocks["lock_closed"], [True])

    async def test_missing_gemini_key_fails_before_processing(self):
        lock_db = _session_with(locked=True)
        patches, mocks = self._patched(lock_db)
        with patches[0], patches[1], patches[2], patches[3], patches[
            4
        ], patches[5]:
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("GEMINI_API_KEY", None)
                with self.assertRaises(MaintenanceRunnerConfigError):
                    await run_maintenance()
        mocks["sweep"].assert_not_awaited()
        self.assertEqual(mocks["job_names"], [])
        lock_db.scalar.assert_not_awaited()

    async def test_one_failure_does_not_stop_the_rest(self):
        lock_db = _session_with(locked=True)
        patches, mocks = self._patched(lock_db)
        mocks["overdue"].side_effect = RuntimeError("overdue boom")
        with patches[0], patches[1], patches[2], patches[3], patches[
            4
        ], patches[5], patches[6]:
            result = await run_maintenance()

        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["failed_operations"], ["overdue"])
        self.assertEqual(result["operations"]["overdue"]["status"], "failed")
        self.assertIn("overdue boom", result["operations"]["overdue"]["error"])
        # Every other operation still ran and every session still closed.
        mocks["sweep"].assert_awaited_once()
        mocks["recurring"].assert_awaited_once()
        mocks["outbox"].assert_awaited_once()
        self.assertEqual(len(mocks["closed"]), 4)
        statements = [str(call.args[0]) for call in lock_db.execute.await_args_list]
        self.assertTrue(any("pg_advisory_unlock" in s for s in statements))

    async def test_dead_lock_connection_does_not_fail_committed_result(self):
        lock_db = _session_with(locked=True)
        lock_db.execute = AsyncMock(side_effect=RuntimeError("connection closed"))
        patches, mocks = self._patched(lock_db)
        with patches[0], patches[1], patches[2], patches[3], patches[
            4
        ], patches[5], patches[6]:
            result = await run_maintenance()

        # Postgres frees the lock when its connection dies; the failed
        # unlock call must not fail the committed operations.
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["failed_operations"], [])
        lock_db.execute.assert_awaited_once()
        self.assertEqual(mocks["lock_closed"], [True])


class MaintenanceRunnerMainTests(unittest.TestCase):
    def test_main_prints_result_and_exits_zero(self):
        with (
            patch.object(
                maintenance_runner,
                "run_maintenance",
                new=AsyncMock(return_value={"status": "ok", "operations": {}}),
            ),
            patch.dict(
                os.environ,
                {"SWEEP_LIMIT": "10", "OUTBOX_LIMIT": "20"},
                clear=False,
            ),
        ):
            with patch("sys.stdout") as stdout:
                code = maintenance_runner.main([])
        self.assertEqual(code, 0)
        payload = json.loads(
            "".join(call.args[0] for call in stdout.write.call_args_list)
        )
        self.assertEqual(payload["status"], "ok")

    def test_main_reports_partial_with_exit_one(self):
        with (
            patch.object(
                maintenance_runner,
                "run_maintenance",
                new=AsyncMock(
                    return_value={"status": "partial", "failed_operations": ["overdue"]}
                ),
            ),
            patch.dict(os.environ, {}, clear=False),
        ):
            with patch("sys.stdout") as stdout:
                code = maintenance_runner.main([])
        self.assertEqual(code, 1)
        payload = json.loads(
            "".join(call.args[0] for call in stdout.write.call_args_list)
        )
        self.assertEqual(payload["status"], "partial")

    def test_main_reports_config_errors_with_exit_two(self):
        with patch.dict(os.environ, {"OUTBOX_LIMIT": "banana"}, clear=False):
            with patch("sys.stdout") as stdout:
                code = maintenance_runner.main([])
        self.assertEqual(code, 2)
        payload = json.loads(
            "".join(call.args[0] for call in stdout.write.call_args_list)
        )
        self.assertEqual(payload["status"], "error")
        self.assertIn("OUTBOX_LIMIT", payload["error"])

    def test_main_reports_runtime_errors_with_exit_one(self):
        with (
            patch.object(
                maintenance_runner,
                "run_maintenance",
                new=AsyncMock(side_effect=RuntimeError("boom")),
            ),
            patch.dict(os.environ, {}, clear=False),
        ):
            with patch("sys.stdout") as stdout:
                code = maintenance_runner.main([])
        self.assertEqual(code, 1)
        payload = json.loads(
            "".join(call.args[0] for call in stdout.write.call_args_list)
        )
        self.assertEqual(payload["status"], "error")
        self.assertIn("boom", payload["error"])


class MemoryEnqueueRetentionTests(unittest.IsolatedAsyncioTestCase):
    async def test_publish_task_is_retained_until_done(self):
        import asyncio
        import threading

        from app.memory import tasks as memory_tasks

        release = threading.Event()
        started = threading.Event()

        def slow_publish(source_type, source_id, user_id):
            started.set()
            release.wait(timeout=30)
            return True

        with patch.object(memory_tasks, "_publish_index_job", slow_publish):
            import uuid

            memory_tasks.enqueue_memory_source_index(
                source_type="brain_dump",
                source_id=uuid.uuid4(),
                user_id=uuid.uuid4(),
            )
            self.assertTrue(await asyncio.to_thread(started.wait, 30))
            pending = [
                task
                for task in memory_tasks._PENDING_PUBLISHES
                if not task.done()
            ]
            self.assertEqual(len(pending), 1)
            release.set()
            await asyncio.wait_for(asyncio.gather(*pending), timeout=30)
        await asyncio.sleep(0)
        self.assertEqual(
            [task for task in memory_tasks._PENDING_PUBLISHES if not task.done()],
            [],
        )


class MemoryEnqueueSyncTests(unittest.TestCase):
    def test_sync_publish_failure_returns_false_without_raising(self):
        import uuid

        from app.memory import tasks as memory_tasks

        with patch.object(
            memory_tasks.index_memory_source_job,
            "delay",
            side_effect=Exception("max requests limit exceeded"),
        ):
            result = memory_tasks.enqueue_memory_source_index(
                source_type="brain_dump",
                source_id=uuid.uuid4(),
                user_id=uuid.uuid4(),
            )
        self.assertFalse(result)
