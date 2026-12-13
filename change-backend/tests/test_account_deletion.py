import os
import re
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from fastapi import HTTPException  # noqa: E402

from app.memory import policy  # noqa: E402
from app.users import deletion  # noqa: E402
from app.users import dependencies as user_dependencies  # noqa: E402
from app.users import routers as users_routers  # noqa: E402
from app.users import supabase_admin  # noqa: E402
from app.users.deletion import USER_OWNED_TABLES  # noqa: E402

USER = uuid.uuid4()
OTHER_USER = uuid.uuid4()


class ScriptedDB:
    """Replays a profile lookup, records writes, and can fail mid-deletion."""

    def __init__(self, profile_present=True, fail_on_call=None):
        self.profile_present = profile_present
        self.fail_on_call = fail_on_call
        self.statements = []
        self.commits = 0
        self.rollbacks = 0
        self.calls = 0

    async def execute(self, statement, params=None):
        self.calls += 1
        if self.fail_on_call is not None and self.calls == self.fail_on_call:
            raise RuntimeError("simulated database failure")
        self.statements.append((str(statement), params or {}))
        return SimpleNamespace(
            scalar_one_or_none=lambda: (
                USER if self.profile_present else None
            ),
            first=lambda: (
                (USER, None) if self.profile_present else None
            ),
            rowcount=1,
        )

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1

    def deleted_tables(self):
        tables = []
        for statement, _ in self.statements:
            match = re.search(r"DELETE FROM (\w+)", statement, re.IGNORECASE)
            if match:
                tables.append(match.group(1))
        return tables


def valid_credentials():
    return SimpleNamespace(credentials="valid-token")


class DeletionAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_requires_authentication(self):
        with self.assertRaises(HTTPException) as raised:
            await users_routers.delete_my_account(None, ScriptedDB())
        self.assertEqual(raised.exception.status_code, 401)

    async def test_rejects_invalid_token(self):
        with patch.object(
            users_routers, "decode_supabase_token",
            side_effect=ValueError("bad token"),
        ):
            with self.assertRaises(HTTPException) as raised:
                await users_routers.delete_my_account(valid_credentials(), ScriptedDB())
        self.assertEqual(raised.exception.status_code, 401)

    async def test_rejects_missing_subject(self):
        with patch.object(
            users_routers, "decode_supabase_token", return_value={}
        ):
            with self.assertRaises(HTTPException) as raised:
                await users_routers.delete_my_account(valid_credentials(), ScriptedDB())
        self.assertEqual(raised.exception.status_code, 401)

    async def test_deleted_user_cannot_authenticate(self):
        db = ScriptedDB(profile_present=False)
        with patch.object(
            user_dependencies, "decode_supabase_token",
            return_value={"sub": str(USER)},
        ):
            with self.assertRaises(HTTPException) as raised:
                await user_dependencies.get_current_user(valid_credentials(), db)
        self.assertEqual(raised.exception.status_code, 404)


class DeletionFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # These tests assert unconfigured-provider behavior; scrub ambient
        # credentials (e.g. a developer .env loaded via app.database) so the
        # suite stays hermetic and never touches real services.
        self._env_patcher = patch.dict(os.environ)
        self._env_patcher.start()
        os.environ.pop("SUPABASE_URL", None)
        os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)
        self.addCleanup(self._env_patcher.stop)

    async def test_successful_deletion_removes_tables_in_order(self):
        db = ScriptedDB()
        result = await deletion.delete_user_account(db, USER)
        self.assertEqual(result["status"], "deleted")
        self.assertFalse(result["already_deleted"])
        self.assertFalse(result["provider_identity_removed"])
        self.assertEqual(db.deleted_tables(), list(USER_OWNED_TABLES) + ["users"])
        self.assertEqual(db.commits, 1)
        self.assertEqual(db.rollbacks, 0)

    async def test_memory_chunks_and_embeddings_go_before_sources(self):
        db = ScriptedDB()
        await deletion.delete_user_account(db, USER)
        tables = db.deleted_tables()
        self.assertEqual(tables[0], "memory_chunks")
        self.assertLess(tables.index("memory_chunks"), tables.index("brain_dumps"))
        self.assertLess(tables.index("memory_chunks"), tables.index("checkins"))

    async def test_pending_actions_and_idempotency_records_removed(self):
        db = ScriptedDB()
        await deletion.delete_user_account(db, USER)
        tables = db.deleted_tables()
        for table in ("pending_actions", "ai_interactions", "ai_conversations"):
            self.assertIn(table, tables)
        self.assertLess(tables.index("pending_actions"), tables.index("users"))
        self.assertLess(tables.index("ai_interactions"), tables.index("users"))

    async def test_deletion_is_scoped_to_requester_only(self):
        db = ScriptedDB()
        await deletion.delete_user_account(db, USER)
        deletes = [
            params for statement, params in db.statements
            if "delete from" in statement.lower()
        ]
        self.assertGreater(len(deletes), 0)
        for params in deletes:
            self.assertEqual(params.get("user_id"), USER)
            self.assertNotEqual(params.get("user_id"), OTHER_USER)

    async def test_repeated_deletion_reports_already_deleted(self):
        db = ScriptedDB(profile_present=False)
        result = await deletion.delete_user_account(db, USER)
        self.assertEqual(result["status"], "deleted")
        self.assertTrue(result["already_deleted"])
        self.assertEqual(result["tables"], {})
        self.assertEqual(db.deleted_tables(), [])
        self.assertEqual(db.commits, 1)
        self.assertTrue(
            any(
                "insert into deleted_user_identities" in statement.lower()
                for statement, _ in db.statements
            )
        )

    async def test_partial_failure_rolls_back_and_reports_retryable(self):
        db = ScriptedDB(fail_on_call=4)
        with patch.object(
            users_routers, "decode_supabase_token",
            return_value={"sub": str(USER)},
        ):
            with self.assertRaises(HTTPException) as raised:
                await users_routers.delete_my_account(valid_credentials(), db)
        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("safe to retry", raised.exception.detail)
        self.assertEqual(db.commits, 0)
        self.assertEqual(db.rollbacks, 1)

    async def test_route_returns_service_result_on_success(self):
        expected = {
            "status": "deleted",
            "already_deleted": False,
            "provider_identity_removed": False,
            "tables": {"tasks": 2},
        }
        with patch.object(
            users_routers, "decode_supabase_token",
            return_value={"sub": str(USER)},
        ), patch.object(
            users_routers, "delete_user_account",
            new=AsyncMock(return_value=expected),
        ):
            result = await users_routers.delete_my_account(
                valid_credentials(), ScriptedDB()
            )
        self.assertEqual(result, expected)


class ProviderDeletionTests(unittest.IsolatedAsyncioTestCase):
    class _FakeClient:
        def __init__(self, status_code=None, exc=None):
            self.status_code = status_code
            self.exc = exc
            self.calls = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def delete(self, url, headers=None):
            self.calls.append((url, headers))
            if self.exc is not None:
                raise self.exc
            return SimpleNamespace(status_code=self.status_code)

    @staticmethod
    def _configured_env():
        return patch.dict(
            os.environ,
            {
                "SUPABASE_URL": "https://example.supabase.co",
                "SUPABASE_SERVICE_ROLE_KEY": "service-key",
            },
        )

    async def test_skipped_without_configuration(self):
        with patch.dict(os.environ):
            os.environ.pop("SUPABASE_URL", None)
            os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)
            self.assertIsNone(await supabase_admin.delete_auth_user(USER))

    async def test_success_statuses_remove_identity(self):
        for status_code in (200, 201, 204, 404):
            client = self._FakeClient(status_code=status_code)
            with self._configured_env(), patch(
                "httpx.AsyncClient", return_value=client
            ):
                self.assertTrue(await supabase_admin.delete_auth_user(USER))
            url, headers = client.calls[0]
            self.assertIn(f"/auth/v1/admin/users/{USER}", url)
            self.assertEqual(headers["Authorization"], "Bearer service-key")
            self.assertNotIn("service-key", url)

    async def test_rejection_and_errors_report_failure(self):
        with self._configured_env(), patch(
            "httpx.AsyncClient",
            return_value=self._FakeClient(status_code=500),
        ):
            self.assertFalse(await supabase_admin.delete_auth_user(USER))
        with self._configured_env(), patch(
            "httpx.AsyncClient",
            return_value=self._FakeClient(exc=RuntimeError("down")),
        ):
            self.assertFalse(await supabase_admin.delete_auth_user(USER))

    async def test_service_reports_provider_outcome(self):
        for hook_result, expected in ((True, True), (False, False), (None, False)):
            with patch.object(
                deletion, "delete_auth_user", new=AsyncMock(return_value=hook_result)
            ):
                result = await deletion.delete_user_account(ScriptedDB(), USER)
            self.assertEqual(result["provider_identity_removed"], expected)

    async def test_repeat_deletion_retries_provider_removal(self):
        hook = AsyncMock(return_value=True)
        with patch.object(deletion, "delete_auth_user", new=hook):
            result = await deletion.delete_user_account(
                ScriptedDB(profile_present=False), USER
            )
        self.assertTrue(result["already_deleted"])
        self.assertTrue(result["provider_identity_removed"])
        hook.assert_awaited_once_with(USER)


class ConsentSettingsIntactTests(unittest.IsolatedAsyncioTestCase):
    async def test_consent_settings_still_work(self):
        db = ScriptedDB()
        ai_result = await policy.set_ai_processing(db, USER, True)
        memory_result = await policy.set_personal_memory(db, USER, True)
        self.assertEqual(ai_result, {"ai_processing": True})
        self.assertTrue(memory_result["enabled"])
        sql = " ".join(statement for statement, _ in db.statements).lower()
        self.assertIn("update users set ai_processing_enabled", sql)
        self.assertIn("update users set personal_memory_enabled", sql)


if __name__ == "__main__":
    unittest.main()
