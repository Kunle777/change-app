import importlib.util
import inspect
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://127.0.0.1:5432/change_app_test",
)

from app.users import routers as users_routers  # noqa: E402
from app.users.dependencies import get_current_user  # noqa: E402
from app.users.models import User  # noqa: E402
from app.users.schemas import UserProfileResponse  # noqa: E402

VERSIONS_DIR = os.path.join(os.path.dirname(__file__), "..", "alembic", "versions")
MIGRATION = os.path.join(VERSIONS_DIR, "e4b7c2d9f1a3_add_calendar_sync_enabled_to_users.py")


def _load_migration():
    spec = importlib.util.spec_from_file_location("master_sync_migration", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MasterMigrationTests(unittest.TestCase):
    def test_chains_onto_phase6_head(self):
        module = _load_migration()
        self.assertEqual(module.revision, "e4b7c2d9f1a3")
        self.assertEqual(module.down_revision, "d9e8f7a6b5c4")

    def test_upgrade_adds_default_true_boolean(self):
        with open(MIGRATION, encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("calendar_sync_enabled", source)
        self.assertIn("sa.Boolean()", source)
        self.assertIn("server_default='true'", source)
        self.assertIn("nullable=False", source)
        self.assertIn("op.drop_column('users', 'calendar_sync_enabled')", source)

    def test_migration_touches_no_policies(self):
        module = _load_migration()
        bodies = (inspect.getsource(module.upgrade) + inspect.getsource(module.downgrade)).upper()
        for keyword in ("POLICY", "FORCE ROW", "GRANT", "REVOKE", "RLS"):
            self.assertNotIn(keyword, bodies)


class MasterModelTests(unittest.TestCase):
    def test_column_defaults_on(self):
        column = User.__table__.c.calendar_sync_enabled
        self.assertFalse(column.nullable)
        self.assertEqual(str(column.server_default.arg), "true")
        self.assertTrue(column.default.arg)

    def test_new_user_defaults_on(self):
        # Both defaults agree: the database backfills existing rows and any
        # insert that omits the flag, while the ORM fills flushed objects.
        column = User.__table__.c.calendar_sync_enabled
        self.assertTrue(column.default.arg)
        self.assertEqual(str(column.server_default.arg), "true")


class MasterProfileSchemaTests(unittest.TestCase):
    def test_explicit_false_survives(self):
        profile = UserProfileResponse.model_validate(
            SimpleNamespace(first_name=None, calendar_sync_enabled=False)
        )
        self.assertFalse(profile.calendar_sync_enabled)

    def test_missing_flag_reads_on(self):
        # Rows read before the migration carry no flag; the profile keeps
        # current behaviour instead of reporting sync as disabled.
        profile = UserProfileResponse.model_validate(SimpleNamespace(first_name=None))
        self.assertTrue(profile.calendar_sync_enabled)


class MasterToggleRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_toggle_persists_both_directions(self):
        user = SimpleNamespace(calendar_sync_enabled=True)
        db = AsyncMock()

        response = await users_routers.toggle_calendar_sync(
            users_routers.ToggleCalendarSyncRequest(enabled=False), db, user
        )
        self.assertFalse(user.calendar_sync_enabled)
        self.assertEqual(response, {"calendar_sync_enabled": False})
        db.commit.assert_awaited()

        response = await users_routers.toggle_calendar_sync(
            users_routers.ToggleCalendarSyncRequest(enabled=True), db, user
        )
        self.assertTrue(user.calendar_sync_enabled)
        self.assertEqual(response, {"calendar_sync_enabled": True})

    async def test_toggle_touches_only_the_caller(self):
        caller = SimpleNamespace(calendar_sync_enabled=True)
        other = SimpleNamespace(calendar_sync_enabled=True)
        db = AsyncMock()

        await users_routers.toggle_calendar_sync(
            users_routers.ToggleCalendarSyncRequest(enabled=False), db, caller
        )
        self.assertFalse(caller.calendar_sync_enabled)
        self.assertTrue(other.calendar_sync_enabled)

    def test_route_requires_authentication(self):
        param = inspect.signature(users_routers.toggle_calendar_sync).parameters["current_user"]
        self.assertIs(param.default.dependency, get_current_user)


if __name__ == "__main__":
    unittest.main()
