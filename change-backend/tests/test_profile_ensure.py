import os
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from fastapi import HTTPException  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402

from app.users import routers as users_routers  # noqa: E402

USER = uuid.uuid4()


class EnsureDB:
    def __init__(self, selects=(), commit_errors=(), deleted_identity=False):
        self.selects = list(selects)
        self.commit_errors = list(commit_errors)
        self.deleted_identity = deleted_identity
        self.statements = []
        self.added = []
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, statement, params=None):
        statement_text = str(statement)
        self.statements.append((statement_text, params or {}))
        if "DELETED_USER_IDENTITIES" in statement_text.upper():
            return SimpleNamespace(
                scalar_one_or_none=lambda: USER if self.deleted_identity else None
            )
        return SimpleNamespace(
            scalar_one_or_none=lambda: (
                self.selects.pop(0) if self.selects else None
            )
        )

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        if self.commit_errors:
            raise self.commit_errors.pop(0)
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


def valid_credentials():
    return SimpleNamespace(credentials="valid-token")


def decoded_as(user_id):
    return patch.object(
        users_routers, "decode_supabase_token", return_value={"sub": str(user_id)}
    )


class EnsureProfileTests(unittest.IsolatedAsyncioTestCase):
    async def test_requires_authentication(self):
        with self.assertRaises(HTTPException) as raised:
            await users_routers.ensure_my_profile(
                users_routers.EnsureProfileRequest(), None, EnsureDB()
            )
        self.assertEqual(raised.exception.status_code, 401)

    async def test_rejects_invalid_token(self):
        with patch.object(
            users_routers, "decode_supabase_token", side_effect=ValueError("bad")
        ):
            with self.assertRaises(HTTPException) as raised:
                await users_routers.ensure_my_profile(
                    users_routers.EnsureProfileRequest(), valid_credentials(), EnsureDB()
                )
        self.assertEqual(raised.exception.status_code, 401)

    async def test_sets_rls_identity_before_profile_select(self):
        db = EnsureDB(selects=[SimpleNamespace(id=USER, first_name="Ada")])
        with decoded_as(USER):
            await users_routers.ensure_my_profile(
                users_routers.EnsureProfileRequest(), valid_credentials(), db
            )
        self.assertIn("set_config('app.current_user_id'", db.statements[0][0])
        self.assertIn("PG_ADVISORY_XACT_LOCK", db.statements[1][0].upper())
        self.assertIn("DELETED_USER_IDENTITIES", db.statements[2][0].upper())
        self.assertIn("FROM users", db.statements[3][0])

    async def test_deleted_identity_cannot_recreate_profile(self):
        db = EnsureDB(deleted_identity=True)
        with decoded_as(USER):
            with self.assertRaises(HTTPException) as raised:
                await users_routers.ensure_my_profile(
                    users_routers.EnsureProfileRequest(),
                    valid_credentials(),
                    db,
                )
        self.assertEqual(raised.exception.status_code, 410)
        self.assertEqual(db.added, [])
        self.assertEqual(db.commits, 0)

    async def test_creates_missing_profile_with_name(self):
        db = EnsureDB(selects=[None])
        with decoded_as(USER):
            user = await users_routers.ensure_my_profile(
                users_routers.EnsureProfileRequest(first_name="  Ada  "),
                valid_credentials(),
                db,
            )
        self.assertEqual(user.id, USER)
        self.assertEqual(user.first_name, "Ada")
        self.assertEqual(len(db.added), 1)
        self.assertEqual(db.commits, 1)

    async def test_returns_existing_profile_without_insert(self):
        existing = SimpleNamespace(id=USER, first_name="Ada")
        db = EnsureDB(selects=[existing])
        with decoded_as(USER):
            user = await users_routers.ensure_my_profile(
                users_routers.EnsureProfileRequest(first_name="Grace"),
                valid_credentials(),
                db,
            )
        self.assertIs(user, existing)
        self.assertEqual(existing.first_name, "Ada")
        self.assertEqual(db.added, [])
        self.assertEqual(db.commits, 0)

    async def test_backfills_missing_name_only(self):
        existing = SimpleNamespace(id=USER, first_name=None)
        db = EnsureDB(selects=[existing])
        with decoded_as(USER):
            await users_routers.ensure_my_profile(
                users_routers.EnsureProfileRequest(first_name="Ada"),
                valid_credentials(),
                db,
            )
        self.assertEqual(existing.first_name, "Ada")
        self.assertEqual(db.commits, 1)

    async def test_concurrent_provision_recovers(self):
        existing = SimpleNamespace(id=USER, first_name=None)
        db = EnsureDB(
            selects=[None, existing],
            commit_errors=[IntegrityError("INSERT", {}, Exception("dup"))],
        )
        with decoded_as(USER):
            user = await users_routers.ensure_my_profile(
                users_routers.EnsureProfileRequest(), valid_credentials(), db
            )
        self.assertIs(user, existing)
        self.assertEqual(db.rollbacks, 1)

    async def test_concurrent_provision_without_row_is_not_found(self):
        db = EnsureDB(
            selects=[None, None],
            commit_errors=[IntegrityError("INSERT", {}, Exception("dup"))],
        )
        with decoded_as(USER):
            with self.assertRaises(HTTPException) as raised:
                await users_routers.ensure_my_profile(
                    users_routers.EnsureProfileRequest(), valid_credentials(), db
                )
        self.assertEqual(raised.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
