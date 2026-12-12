import os
import unittest
from unittest.mock import patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from app.database import get_database_url, get_migration_url  # noqa: E402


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

    def test_migration_url_falls_back_to_single_url(self):
        with patch.dict(os.environ, {}, clear=True):
            os.environ["DATABASE_URL"] = "postgresql://app@localhost/x"
            self.assertEqual(
                get_migration_url(), "postgresql://app@localhost/x"
            )

    def test_migration_url_required(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError):
                get_migration_url()


if __name__ == "__main__":
    unittest.main()
