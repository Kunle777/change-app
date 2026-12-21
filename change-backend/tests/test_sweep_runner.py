"""Standalone sweep runner: lock, config, and output contract.

Fully mocked: no PostgreSQL, Redis, Celery, or Gemini interaction.
Postgres concurrency coverage lives in test_memory_postgres.py.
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

from app.memory import sweep_runner  # noqa: E402
from app.memory.sweep_runner import (  # noqa: E402
    SweepRunnerConfigError,
    parse_limit,
    run_sweep_once,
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


class SweepRunnerImportTests(unittest.TestCase):
    def test_fresh_interpreter_imports_no_celery_kombu_or_redis(self):
        probe = (
            "import sys; import app.memory.sweep_runner; "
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


class SweepRunnerLimitTests(unittest.TestCase):
    def test_default_and_valid_values(self):
        self.assertEqual(parse_limit(None), 50)
        self.assertEqual(parse_limit(""), 50)
        self.assertEqual(parse_limit("10"), 10)
        self.assertEqual(parse_limit("1"), 1)
        self.assertEqual(parse_limit("1000"), 1000)

    def test_invalid_values_rejected(self):
        for raw in ("0", "-3", "1001", "abc", "5.5", "10x"):
            with self.subTest(raw=raw), self.assertRaises(SweepRunnerConfigError):
                parse_limit(raw)


class SweepRunnerExecutionTests(unittest.IsolatedAsyncioTestCase):
    def _patched(self, db, stats=None):
        stats = {"indexed": 2, "failed": 0, "reembedded": 1} if stats is None else stats
        sweep = AsyncMock(return_value=stats)
        sessions = Mock(return_value=_session_cm(db))
        return (
            patch.object(sweep_runner, "maintenance_db_session", sessions),
            patch.object(sweep_runner, "sweep_memory_index", sweep),
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
            sweep,
            sessions,
        )

    async def test_success_acquires_runs_and_unlocks(self):
        db = _session_with(locked=True)
        enter, sweep_patch, env, sweep, sessions = self._patched(db)
        with enter, sweep_patch, env:
            result = await run_sweep_once(limit=25)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(
            (result["indexed"], result["failed"], result["reembedded"]), (2, 0, 1)
        )
        self.assertGreaterEqual(result["duration_seconds"], 0)
        sweep.assert_awaited_once_with(db, limit=25)
        sessions.assert_called_once_with(sweep_runner.JOB_NAME)
        statements = [
            str(call.args[0]) for call in db.execute.await_args_list
        ]
        self.assertTrue(
            any("pg_advisory_unlock" in statement for statement in statements)
        )
        lock_call = db.scalar.await_args
        self.assertIn("pg_try_advisory_lock", str(lock_call.args[0]))

    async def test_contention_skips_without_sweeping_or_unlocking(self):
        db = _session_with(locked=False)
        enter, sweep_patch, env, sweep, _ = self._patched(db)
        with enter, sweep_patch, env:
            result = await run_sweep_once(limit=25)
        self.assertEqual(result["status"], "skipped_locked")
        sweep.assert_not_awaited()
        db.execute.assert_not_awaited()

    async def test_missing_gemini_key_fails_before_processing(self):
        db = _session_with(locked=True)
        enter, sweep_patch, _, sweep, sessions = self._patched(db)
        with enter, sweep_patch, patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GEMINI_API_KEY", None)
            with self.assertRaises(SweepRunnerConfigError):
                await run_sweep_once(limit=25)
        sessions.assert_not_called()
        sweep.assert_not_awaited()

    async def test_unlock_runs_when_sweep_raises(self):
        db = _session_with(locked=True)
        sessions = Mock(return_value=_session_cm(db))
        sweep = AsyncMock(side_effect=RuntimeError("boom"))
        with (
            patch.object(sweep_runner, "maintenance_db_session", sessions),
            patch.object(sweep_runner, "sweep_memory_index", sweep),
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
        ):
            with self.assertRaises(RuntimeError):
                await run_sweep_once(limit=25)
        statements = [str(call.args[0]) for call in db.execute.await_args_list]
        self.assertTrue(
            any("pg_advisory_unlock" in statement for statement in statements)
        )


class SweepRunnerMainTests(unittest.TestCase):
    def test_main_prints_result_and_exits_zero(self):
        with (
            patch.object(
                sweep_runner,
                "run_sweep_once",
                new=AsyncMock(return_value={"status": "ok", "indexed": 1}),
            ),
            patch.dict(os.environ, {"SWEEP_LIMIT": "10"}, clear=False),
        ):
            with patch("sys.stdout") as stdout:
                code = sweep_runner.main([])
        self.assertEqual(code, 0)
        payload = json.loads("".join(call.args[0] for call in stdout.write.call_args_list))
        self.assertEqual(payload["status"], "ok")

    def test_main_reports_config_errors_with_exit_two(self):
        with patch.dict(os.environ, {"SWEEP_LIMIT": "banana"}, clear=False):
            with patch("sys.stdout") as stdout:
                code = sweep_runner.main([])
        self.assertEqual(code, 2)
        payload = json.loads("".join(call.args[0] for call in stdout.write.call_args_list))
        self.assertEqual(payload["status"], "error")
        self.assertIn("SWEEP_LIMIT", payload["error"])

    def test_main_reports_runtime_errors_with_exit_one(self):
        with (
            patch.object(
                sweep_runner,
                "run_sweep_once",
                new=AsyncMock(side_effect=RuntimeError("boom")),
            ),
            patch.dict(os.environ, {}, clear=False),
        ):
            with patch("sys.stdout") as stdout:
                code = sweep_runner.main([])
        self.assertEqual(code, 1)
        payload = json.loads("".join(call.args[0] for call in stdout.write.call_args_list))
        self.assertEqual(payload["status"], "error")
        self.assertIn("boom", payload["error"])
