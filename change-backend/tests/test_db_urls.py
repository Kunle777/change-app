import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from app.database import get_database_url, get_migration_url  # noqa: E402
from app.db_config import alembic_url_for_config  # noqa: E402


class DatabaseUrlTests(unittest.TestCase):
    def test_runtime_url_has_no_owner_fallback(self):
        with patch.dict(os.environ, {}, clear=True):
            os.environ["SUPABASE_DB_URL"] = "postgresql://owner@localhost/x"
            with self.assertRaises(RuntimeError):
                get_database_url()
            os.environ["DATABASE_URL"] = "postgresql://app@localhost/x"
            self.assertEqual(
                get_database_url(), "postgresql://app@localhost/x"
            )

    def test_runtime_url_required(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError):
                get_database_url()

    def test_migration_url_prefers_owner(self):
        with patch.dict(os.environ, {}, clear=True):
            os.environ["DATABASE_URL"] = "postgresql://app@localhost/x"
            os.environ["SUPABASE_DB_URL"] = "postgresql://owner@localhost/x"
            self.assertEqual(
                get_migration_url(), "postgresql://owner@localhost/x"
            )

    def test_migration_url_allows_explicit_shared_role(self):
        with patch.dict(os.environ, {}, clear=True):
            os.environ["DATABASE_URL"] = "postgresql://app@localhost/x"
            os.environ["SUPABASE_DB_URL"] = "postgresql://app@localhost/x"
            self.assertEqual(
                get_migration_url(), "postgresql://app@localhost/x"
            )

    def test_migration_url_never_falls_back_to_runtime_role(self):
        with patch.dict(os.environ, {}, clear=True):
            os.environ["DATABASE_URL"] = "postgresql://app@localhost/x"
            with self.assertRaisesRegex(RuntimeError, "SUPABASE_DB_URL"):
                get_migration_url()

    def test_migration_url_required(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError):
                get_migration_url()

    def test_alembic_url_normalizes_driver_and_escapes_interpolation(self):
        self.assertEqual(
            alembic_url_for_config(
                "postgresql+asyncpg://app:p%40ss@localhost/db"
            ),
            "postgresql://app:p%%40ss@localhost/db",
        )
        self.assertEqual(
            alembic_url_for_config("postgres://app@localhost/db"),
            "postgresql://app@localhost/db",
        )

    def test_offline_alembic_loads_owner_url_without_runtime_url(self):
        backend_dir = Path(__file__).resolve().parents[1]
        environment = os.environ.copy()
        environment.pop("DATABASE_URL", None)
        environment["DATABASE_URL"] = (
            "postgresql://app:test@127.0.0.1/change_app_test"
        )
        environment["SUPABASE_DB_URL"] = (
            "postgresql://owner:p%40ss@127.0.0.1/change_app_test"
        )
        environment["PYTHON_DOTENV_DISABLED"] = "1"
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
            cwd=backend_dir,
            env=environment,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class DotenvBootstrapTests(unittest.TestCase):
    def _resolve_model(self, prelude, extra_env=None):
        backend_dir = Path(__file__).resolve().parents[1]
        environment = os.environ.copy()
        # Scrub model vars (any casing): the child must resolve from its
        # own dotenv loading, not from this already-bootstrapped process.
        for key in [
            k
            for k in environment
            if k.lower() in {"embedding_model", "gemini_embedding_model"}
        ]:
            environment.pop(key)
        environment.update(extra_env or {})
        environment["DATABASE_URL"] = (
            "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test"
        )
        environment["PYTHONPATH"] = str(backend_dir)
        probe = (
            f"{prelude}import app.memory.config as config; "
            "print(config.EMBEDDING_MODEL)"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            timeout=180,
            cwd=backend_dir,
            env=environment,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        return result.stdout.strip().splitlines()[-1]

    def test_embedding_model_ignores_import_order(self):
        """Config-first and database-first imports must resolve the same
        model. A default bound before dotenv loads would mark every chunk
        stale-model and re-embed the whole index on every run."""
        config_first = self._resolve_model("")
        database_first = self._resolve_model("import app.database; ")
        self.assertEqual(config_first, database_first)

    def test_explicit_embedding_model_wins_over_gemini_var(self):
        model = self._resolve_model(
            "",
            {
                "EMBEDDING_MODEL": "probe-primary-model",
                "GEMINI_EMBEDDING_MODEL": "probe-fallback-model",
            },
        )
        self.assertEqual(model, "probe-primary-model")

    def test_gemini_var_used_when_primary_absent(self):
        model = self._resolve_model(
            "", {"GEMINI_EMBEDDING_MODEL": "probe-fallback-model"}
        )
        self.assertEqual(model, "probe-fallback-model")


if __name__ == "__main__":
    unittest.main()
