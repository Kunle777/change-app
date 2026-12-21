"""Closure tests: no Celery/Beat/Redis-broker dependency remains.

After the cutover, background work runs only through the hourly
maintenance runner (cron → PostgreSQL). These tests prove:

- The API imports and serves with broker packages uninstallable and
  no Redis credentials configured.
- No dispatch call or broker import exists in app code.
- The removed Celery modules stay gone.
- No server code path sends push notifications (device-local only).
"""

import importlib.util
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path


BACKEND_DIR = Path(__file__).resolve().parents[1]
APP_DIR = BACKEND_DIR / "app"

BLOCKER_PRELUDE = """import importlib.abc
import sys
BLOCKED = {'celery', 'kombu', 'redis', 'billard'}
class _Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split('.')[0] in BLOCKED:
            raise ImportError('blocked broker import: ' + name)
        return None
sys.meta_path.insert(0, _Blocker())
"""

DISPATCH_PATTERNS = (
    r"\.delay\s*\(",
    r"\.apply_async\s*\(",
    r"\bsend_task\s*\(",
    r"^\s*from\s+celery\b",
    r"^\s*import\s+celery\b",
    r"^\s*from\s+kombu\b",
    r"^\s*import\s+kombu\b",
    r"^\s*from\s+redis\b",
    r"^\s*import\s+redis\b",
    r"\bCelery\s*\(",
    r"\bcrontab\s*\(",
    r"beat_schedule",
)


def _scrub_redis(environment):
    for key in [
        k
        for k in environment
        if k.lower() in {"redis_url", "rate_limit_storage_uri"}
    ]:
        environment.pop(key)
    return environment


def _child_env():
    environment = _scrub_redis(os.environ.copy())
    # Explicit memory limiter: the child loads .env (which carries a
    # REDIS_URL), and explicit env wins over dotenv, exactly as the
    # required production setting does.
    environment["RATE_LIMIT_STORAGE_URI"] = "memory://"
    environment["DATABASE_URL"] = (
        "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test"
    )
    environment["PYTHONPATH"] = str(BACKEND_DIR)
    return environment


class NoBrokerImportTests(unittest.TestCase):
    def test_api_starts_without_broker_packages_or_redis(self):
        """Post-removal API shape: broker packages uninstallable, no
        Redis credentials, app imports, limiter is in-process, /health
        serves."""
        probe = (
            BLOCKER_PRELUDE
            + "import main; "
            "from app.users.security import limiter; "
            "assert type(limiter._storage).__name__ == 'MemoryStorage', "
            "type(limiter._storage); "
            "from fastapi.testclient import TestClient; "
            "r = TestClient(main.app, raise_server_exceptions=False)"
            ".get('/health'); "
            "assert r.status_code == 200, r.status_code; "
            "print('STARTUP_OK')"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            timeout=180,
            cwd=BACKEND_DIR,
            env=_child_env(),
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertIn("STARTUP_OK", result.stdout)

    def test_redis_uri_without_redis_package_fails_fast(self):
        """Strictness pin: a redis:// limiter URI with no redis package
        must fail loudly at startup, never silently unlimit. Deploy
        prerequisite: set RATE_LIMIT_STORAGE_URI=memory:// before or
        with the commit that drops the redis package."""
        probe = (
            BLOCKER_PRELUDE
            + "import os\n"
            "os.environ['RATE_LIMIT_STORAGE_URI'] = 'redis://x:6379/0'\n"
            "try:\n"
            "    import app.users.security\n"
            "except Exception as error:\n"
            "    print('FAILED_FAST', type(error).__name__)\n"
            "else:\n"
            "    print('UNEXPECTEDLY_STARTED')"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            timeout=180,
            cwd=BACKEND_DIR,
            env=_child_env(),
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertIn("FAILED_FAST", result.stdout)


class NoDispatchCodeTests(unittest.TestCase):
    def _scan(self, pattern, *, exclude_names=()):
        hits = []
        targets = sorted(APP_DIR.rglob("*.py")) + [BACKEND_DIR / "main.py"]
        for path in targets:
            if path.name in exclude_names:
                continue
            for number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1
            ):
                if re.search(pattern, line):
                    hits.append(f"{path.relative_to(BACKEND_DIR)}:{number}")
        return hits

    def test_no_dispatch_calls_or_broker_imports_in_app(self):
        hits = []
        for pattern in DISPATCH_PATTERNS:
            hits.extend(self._scan(pattern))
        self.assertEqual(hits, [])

    def test_removed_celery_modules_stay_gone(self):
        for module in ("celery_app", "app.tasks_celery", "app.memory.tasks"):
            with self.subTest(module=module):
                self.assertIsNone(importlib.util.find_spec(module))

    def test_no_server_side_push_dispatch(self):
        # fcm.py exists but must stay unreferenced: reminders are
        # device-local and nothing server-side may send pushes.
        refs = self._scan(r"send_push_notification")
        self.assertEqual(refs, [])
        import_hits = self._scan(r"^\s*(from|import)\s+fcm\b")
        self.assertEqual(import_hits, [])


if __name__ == "__main__":
    unittest.main()
