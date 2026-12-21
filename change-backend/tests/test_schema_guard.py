"""Startup schema guard: a deploy without its migration must fail loudly.

Regression coverage for the production outage where task creation and task
lists 500'd with "column does not exist" because migration a7e4c1d9f306 had
not run. All database access here is mocked; no live connection is made.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from sqlalchemy.exc import OperationalError, ProgrammingError

from app.schema_guard import REQUIRED_COLUMNS, verify_schema_compatible


def _engine_with(execute_side_effect=None, connect_side_effect=None):
    connection = AsyncMock()
    if execute_side_effect is not None:
        connection.execute = AsyncMock(side_effect=execute_side_effect)
    context = AsyncMock()
    context.__aenter__ = AsyncMock(return_value=connection)
    context.__aexit__ = AsyncMock(return_value=False)
    if connect_side_effect is not None:
        connect = Mock(side_effect=connect_side_effect)
    else:
        connect = Mock(return_value=context)
    return SimpleNamespace(connect=connect)


def _missing_column_error(column):
    return ProgrammingError(
        "SELECT ...",
        {},
        Exception(f'column "{column}" does not exist'),
    )


class SchemaGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_healthy_schema_boots(self):
        await verify_schema_compatible(_engine_with())
        for table, column, _ in REQUIRED_COLUMNS:
            self.assertTrue(table and column)

    async def test_missing_columns_fail_with_migration_named(self):
        engine = _engine_with(
            execute_side_effect=lambda *args, **kwargs: (_ for _ in ()).throw(
                _missing_column_error("tasks.client_request_key")
            )
        )
        with self.assertRaises(RuntimeError) as raised:
            await verify_schema_compatible(engine)
        message = str(raised.exception)
        self.assertIn("a7e4c1d9f306", message)
        self.assertIn("tasks.client_request_key", message)
        self.assertIn("pending_actions.action_fingerprint", message)
        self.assertIn("alembic upgrade head", message)

    async def test_unreachable_database_warns_and_boots(self):
        engine = _engine_with(
            connect_side_effect=OperationalError("connect", {}, Exception("down"))
        )
        with self.assertLogs("app.schema_guard", level="WARNING"):
            await verify_schema_compatible(engine)

    async def test_unexpected_sql_error_still_raises(self):
        engine = _engine_with(
            execute_side_effect=ProgrammingError(
                "SELECT ...", {}, Exception('permission denied for table "tasks"')
            )
        )
        with self.assertRaises(ProgrammingError):
            await verify_schema_compatible(engine)
