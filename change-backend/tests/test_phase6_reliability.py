"""Phase 6 regression tests: retry, timeout, and accounting reliability.

Covers atomic usage consume/refund, the idempotency advisory lock,
rate-limit attachment with a JSON 429 shape, generation/DB timeouts, and
off-loop model calls. External model calls are never made; database access
uses scripted fakes. True concurrency (lock serialization and the consume
race) runs live against a DISPOSABLE test database migrated to the
current head. Never point this at production or shared data:

    PHASE6_TEST_DATABASE_URL=postgresql://.../elvyn_p6_test \
        python -m pytest tests/test_phase6_reliability.py -q -p no:cacheprovider

The database name must contain "test" or every live test fails closed.
"""

import asyncio
import json
import os
import threading
import unittest
import uuid
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)
os.environ.setdefault("GEMINI_API_KEY", "test-key")

from sqlalchemy import delete, select, text  # noqa: E402
from sqlalchemy.dialects import postgresql  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402
from slowapi.errors import RateLimitExceeded  # noqa: E402

import main  # noqa: E402
from app import database  # noqa: E402
from app.ai import gemini  # noqa: E402
from app.ai import routers as ai_routers  # noqa: E402
from app.ai import service as ai_service  # noqa: E402
from app.ai.errors import classify_ai_failure  # noqa: E402
from app.ai.models import AIUsageLog  # noqa: E402
from app.braindump import routers as braindump_routers  # noqa: E402
from app.db_context import set_request_user  # noqa: E402
from app.tasks import routers as tasks_routers  # noqa: E402
from app.tasks import service as tasks_service  # noqa: E402
from app.users.models import User  # noqa: E402

PHASE6_TEST_DATABASE_URL = os.getenv("PHASE6_TEST_DATABASE_URL")
if PHASE6_TEST_DATABASE_URL:
    parsed_url = make_url(PHASE6_TEST_DATABASE_URL)
    if parsed_url.drivername in {"postgres", "postgresql"}:
        parsed_url = parsed_url.set(drivername="postgresql+asyncpg")
    PHASE6_TEST_DATABASE_URL = parsed_url.render_as_string(hide_password=False)


class FakeResult:
    def __init__(self, scalar=None):
        self._scalar = scalar

    def scalar_one_or_none(self):
        return self._scalar


class FakeSession:
    def __init__(self, result=None):
        self.execute = AsyncMock(return_value=FakeResult(result))
        self.commit = AsyncMock()
        self.rollback = AsyncMock()
        self.bind = FakeBind()


class FakeConnection:
    def __init__(self):
        self.statements = []
        self.active_transaction = False
        self.commit = AsyncMock()
        self.rollback = AsyncMock(side_effect=self._rollback)
        self.invalidate = AsyncMock()

    def _rollback(self):
        self.active_transaction = False

    def in_transaction(self):
        return self.active_transaction

    async def execute(self, statement, params=None):
        self.active_transaction = True
        self.statements.append((statement, params or {}))
        return SimpleNamespace(scalar_one=lambda: True)


class FakeConnectionContext:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, *_):
        return False


class FakeBind:
    def __init__(self):
        self.connection = FakeConnection()

    def connect(self):
        return FakeConnectionContext(self.connection)


def _compiled(statement):
    return str(
        statement.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    ).upper()


class UsageAccountingTests(unittest.IsolatedAsyncioTestCase):
    async def test_consume_is_a_single_conditional_upsert(self):
        db = FakeSession(3)
        user_id = uuid.uuid4()

        ok = await ai_service.consume_usage(db, user_id)

        self.assertTrue(ok)
        db.execute.assert_awaited_once()
        compiled = _compiled(db.execute.await_args.args[0])
        self.assertIn("INSERT INTO AI_USAGE_LOGS", compiled)
        self.assertIn("ON CONFLICT", compiled)
        self.assertIn("UQ_USER_USAGE_DATE", compiled)
        # The limit check rides in the same statement: concurrent requests
        # cannot both pass once the row is at the cap.
        self.assertIn("WHERE", compiled)
        self.assertIn(str(ai_service.DAILY_AI_LIMIT), compiled)
        db.commit.assert_awaited_once()

    async def test_consume_returns_false_when_limit_blocks_the_upsert(self):
        db = FakeSession(None)

        ok = await ai_service.consume_usage(db, uuid.uuid4())

        self.assertFalse(ok)
        db.commit.assert_awaited_once()

    async def test_refund_never_drops_below_zero(self):
        db = FakeSession()

        await ai_service.refund_usage(db, uuid.uuid4())

        db.execute.assert_awaited_once()
        self.assertIn("GREATEST", _compiled(db.execute.await_args.args[0]))
        db.commit.assert_awaited_once()

    async def test_guarded_usage_refunds_on_error_and_reraises(self):
        db = FakeSession()
        user_id = uuid.uuid4()
        boom = RuntimeError("generation failed")
        with patch.object(
            ai_service, "refund_usage", new=AsyncMock()
        ) as refund:
            with self.assertRaises(RuntimeError) as raised:
                async with ai_service.guarded_usage(db, user_id):
                    raise boom
        self.assertIs(raised.exception, boom)
        # A failed statement poisons the transaction; the guard rolls back
        # so the refund update can run.
        db.rollback.assert_awaited_once()
        refund.assert_awaited_once_with(db, user_id)

    async def test_guarded_usage_skips_refund_on_success(self):
        db = FakeSession()
        with patch.object(
            ai_service, "refund_usage", new=AsyncMock()
        ) as refund:
            async with ai_service.guarded_usage(db, uuid.uuid4()):
                pass
        refund.assert_not_awaited()
        db.rollback.assert_not_awaited()

    async def test_guarded_usage_refund_failure_does_not_mask_original(self):
        db = FakeSession()
        boom = RuntimeError("generation failed")
        with patch.object(
            ai_service, "refund_usage", new=AsyncMock(side_effect=ValueError("refund"))
        ):
            with self.assertRaises(RuntimeError) as raised:
                async with ai_service.guarded_usage(db, uuid.uuid4()):
                    raise boom
        self.assertIs(raised.exception, boom)


class IdempotencyLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_transaction_lock_brackets_inner_chat_on_same_connection(self):
        db = FakeSession()
        user = SimpleNamespace(id=uuid.uuid4())
        key = uuid.uuid4()
        sentinel = SimpleNamespace(message="done")
        with patch.object(
            ai_service, "_handle_chat_inner", new=AsyncMock(return_value=sentinel)
        ) as inner:
            result = await ai_service.handle_chat(
                db, user, "hello", idempotency_key=key
            )

        self.assertIs(result, sentinel)
        inner.assert_awaited_once()
        connection = db.bind.connection
        self.assertEqual(len(connection.statements), 1)
        statement, params = connection.statements[0]
        self.assertIn("PG_ADVISORY_XACT_LOCK", str(statement).upper())
        self.assertEqual(params["lock_id"], ai_service._idempotency_lock_id(user.id, key))
        connection.rollback.assert_awaited_once()
        self.assertFalse(connection.active_transaction)

    async def test_unlock_runs_when_inner_chat_raises(self):
        db = FakeSession()
        boom = ValueError("bad message")
        with patch.object(
            ai_service, "_handle_chat_inner", new=AsyncMock(side_effect=boom)
        ):
            with self.assertRaises(ValueError) as raised:
                await ai_service.handle_chat(
                    db, SimpleNamespace(id=uuid.uuid4()), "hi",
                    idempotency_key=uuid.uuid4(),
                )
        self.assertIs(raised.exception, boom)
        self.assertEqual(len(db.bind.connection.statements), 1)
        self.assertIn(
            "PG_ADVISORY_XACT_LOCK",
            str(db.bind.connection.statements[0][0]).upper(),
        )
        db.bind.connection.rollback.assert_awaited_once()

    async def test_no_lock_without_idempotency_key(self):
        db = FakeSession()
        sentinel = SimpleNamespace(message="done")
        with patch.object(
            ai_service, "_handle_chat_inner", new=AsyncMock(return_value=sentinel)
        ) as inner:
            result = await ai_service.handle_chat(
                db, SimpleNamespace(id=uuid.uuid4()), "hi"
            )

        self.assertIs(result, sentinel)
        inner.assert_awaited_once()
        db.execute.assert_not_awaited()

    def test_lock_id_is_stable_per_user_and_key(self):
        user_id, key = uuid.uuid4(), uuid.uuid4()
        first = ai_service._idempotency_lock_id(user_id, key)
        self.assertEqual(first, ai_service._idempotency_lock_id(user_id, key))
        self.assertNotEqual(first, ai_service._idempotency_lock_id(user_id, uuid.uuid4()))
        self.assertNotEqual(first, ai_service._idempotency_lock_id(uuid.uuid4(), key))


class RateLimitTests(unittest.IsolatedAsyncioTestCase):
    def test_generation_routes_are_rate_limited(self):
        # slowapi's decorator wraps with functools.wraps; an undecorated
        # route has no __wrapped__ (the original production bug: the limiter
        # existed but was attached to nothing).
        routes = {
            "chat": ai_routers.chat_with_ai_route,
            "evening_summary": ai_routers.evening_summary_route,
            "braindump_parse": braindump_routers.parse_dump_route,
            "voice_parse": tasks_routers.parse_voice_task_route,
            "breakdown": tasks_routers.breakdown_task_route,
        }
        for name, func in routes.items():
            with self.subTest(route=name):
                self.assertTrue(
                    hasattr(func, "__wrapped__"), f"{name} has no rate limit"
                )

    async def test_rate_limit_handler_returns_json_429(self):
        limit = SimpleNamespace(error_message=None, limit="30/minute")
        request = SimpleNamespace(state=SimpleNamespace(request_id="req-9"))

        response = await main.rate_limit_exceeded_handler(
            request, RateLimitExceeded(limit)
        )

        self.assertEqual(response.status_code, 429)
        body = json.loads(response.body)
        self.assertEqual(body["code"], "rate_limited")
        self.assertEqual(body["request_id"], "req-9")
        self.assertIn("wait a moment", body["message"])
        self.assertEqual(response.headers["X-Request-ID"], "req-9")

    def test_suite_limiter_uses_memory_storage(self):
        # The tests/conftest.py default keeps the suite off production
        # Redis. MemoryStorage still enforces limits; it only scopes them
        # per process.
        from app.users.security import limiter

        self.assertEqual(type(limiter._storage).__name__, "MemoryStorage")

    def test_conftest_default_is_overridable(self):
        import subprocess
        import sys
        from pathlib import Path

        conftest = Path(__file__).resolve().parent / "conftest.py"
        probe = (
            "import os, runpy; runpy.run_path(r'%s'); "
            "print(os.environ.get('RATE_LIMIT_STORAGE_URI'))"
            % conftest.as_posix()
        )

        def resolve(extra_env):
            environment = os.environ.copy()
            environment.pop("RATE_LIMIT_STORAGE_URI", None)
            environment.update(extra_env)
            result = subprocess.run(
                [sys.executable, "-c", probe],
                capture_output=True,
                text=True,
                timeout=120,
                cwd=Path(__file__).resolve().parents[1],
                env=environment,
            )
            self.assertEqual(result.returncode, 0, result.stderr[-2000:])
            return result.stdout.strip().splitlines()[-1]

        self.assertEqual(resolve({}), "memory://")
        self.assertEqual(
            resolve({"RATE_LIMIT_STORAGE_URI": "redis://explicit:6379/0"}),
            "redis://explicit:6379/0",
        )

    def test_health_db_enforces_limit_with_memory_storage(self):
        from fastapi.testclient import TestClient

        import main
        from app.database import get_db
        from app.users.dependencies import get_current_user

        main.app.dependency_overrides[get_current_user] = lambda: object()
        main.app.dependency_overrides[get_db] = lambda: AsyncMock()
        self.addCleanup(
            main.app.dependency_overrides.pop, get_current_user, None
        )
        self.addCleanup(main.app.dependency_overrides.pop, get_db, None)
        client = TestClient(main.app, raise_server_exceptions=False)
        # /health/db allows 30/minute per client; other tests may have spent
        # part of the shared window, so loop until the limit trips.
        limited = None
        for _ in range(45):
            response = client.get("/health/db")
            if response.status_code == 429:
                limited = response
                break
            self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(limited, "expected the memory limiter to trip")
        self.assertEqual(limited.json()["code"], "rate_limited")


class TimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_gemini_client_sets_request_timeout(self):
        previous = gemini._client
        gemini._client = None
        self.addCleanup(setattr, gemini, "_client", previous)
        with patch.object(gemini.genai, "Client", new=MagicMock()) as client_cls, patch.dict(
            os.environ, {"GEMINI_API_KEY": "test-key"}
        ):
            gemini.get_client()

        _, kwargs = client_cls.call_args
        self.assertEqual(kwargs["api_key"], "test-key")
        self.assertEqual(
            kwargs["http_options"].timeout, gemini.GEMINI_REQUEST_TIMEOUT_MS
        )
        self.assertEqual(gemini.GEMINI_REQUEST_TIMEOUT_MS, 60_000)

    def test_engine_connect_args_bound_statement_time(self):
        # Enforcement is client-side (asyncpg); the value is pinned here and
        # was verified live against the pooler, which overrides server-side
        # statement_timeout.
        self.assertEqual(database.ENGINE_CONNECT_ARGS["command_timeout"], 30)
        self.assertEqual(database.ENGINE_CONNECT_ARGS["statement_cache_size"], 0)

    def test_asyncio_and_provider_timeouts_classify_retryable(self):
        failure = classify_ai_failure(asyncio.TimeoutError())
        self.assertEqual(failure.code, "request_timeout")
        self.assertEqual(failure.status_code, 504)

        class ReadTimeout(Exception):
            """Mimics httpx.ReadTimeout: timeout by name, not by type."""

        provider_timeout = classify_ai_failure(ReadTimeout("timed out"))
        self.assertEqual(provider_timeout.code, "request_timeout")
        self.assertEqual(provider_timeout.status_code, 504)

    async def test_breakdown_runs_generation_off_event_loop(self):
        seen = {}

        def fake_generate(prompt, context_payload=""):
            seen["thread"] = threading.current_thread()
            return ["first step", "second step"]

        task = SimpleNamespace(title="Write report", description=None)
        with patch.object(
            tasks_service, "get_task_by_id", new=AsyncMock(return_value=task)
        ), patch.object(
            tasks_service,
            "build_system_prompt_for_user",
            new=AsyncMock(return_value=("prompt", None)),
        ), patch.object(
            tasks_service,
            "lock_ai_processing_access",
            new=AsyncMock(return_value=SimpleNamespace(allowed=True, reason="ok")),
        ), patch.object(
            tasks_service.gemini,
            "generate_structured",
            new=MagicMock(side_effect=fake_generate),
        ):
            steps = await tasks_service.breakdown_task(
                SimpleNamespace(), uuid.uuid4(), uuid.uuid4()
            )

        self.assertEqual(steps, ["first step", "second step"])
        self.assertIn("thread", seen)
        self.assertIsNot(seen["thread"], threading.current_thread())


@unittest.skipUnless(
    PHASE6_TEST_DATABASE_URL,
    "Set PHASE6_TEST_DATABASE_URL to a disposable, migrated PostgreSQL test database",
)
@pytest.mark.postgres_integration
class LiveConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        db_name = make_url(PHASE6_TEST_DATABASE_URL).database or ""
        if "test" not in db_name.lower():
            self.fail(
                "PHASE6_TEST_DATABASE_URL must target a database whose name "
                "contains 'test'"
            )
        self.engine = create_async_engine(
            PHASE6_TEST_DATABASE_URL,
            poolclass=NullPool,
            connect_args={"statement_cache_size": 0},
        )
        self.mk = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            live_name = await conn.scalar(text("SELECT current_database()"))
            if "test" not in live_name.lower():
                self.fail("Refusing to write to a database not named as a test database")
        self.temp_users = []

    async def asyncTearDown(self):
        try:
            async with self.mk() as session:
                for user_id in self.temp_users:
                    await set_request_user(session, user_id)
                    await session.execute(
                        delete(AIUsageLog).where(AIUsageLog.user_id == user_id)
                    )
                    await session.execute(delete(User).where(User.id == user_id))
                    await session.commit()
        finally:
            await self.engine.dispose()

    async def test_lock_serializes_concurrent_same_key_holders(self):
        user_id, key = uuid.uuid4(), uuid.uuid4()
        first, second, other = self.mk(), self.mk(), self.mk()
        acquired = asyncio.Event()

        async def hold_second():
            async with ai_service.idempotency_lock(second, user_id, key):
                acquired.set()

        try:
            async with ai_service.idempotency_lock(first, user_id, key):
                contender = asyncio.create_task(hold_second())
                await asyncio.sleep(1)
                self.assertFalse(
                    acquired.is_set(),
                    "second holder must block while the first holds the lock",
                )
                other_key = uuid.uuid4()
                async with asyncio.timeout(10):
                    async with ai_service.idempotency_lock(other, user_id, other_key):
                        pass
            async with asyncio.timeout(10):
                await contender
            self.assertTrue(acquired.is_set())
        finally:
            await first.close()
            await second.close()
            await other.close()

    async def test_duplicate_chat_key_consumes_quota_once(self):
        from starlette.requests import Request

        from app.ai.schemas import ChatRequest, ChatResponse
        from app.memory.policy import MemoryAccess

        user_id, key = uuid.uuid4(), uuid.uuid4()
        user = SimpleNamespace(
            id=user_id,
            ai_processing_enabled=True,
            feature_ai_enabled=True,
            last_active_timezone="UTC",
        )
        state = {"completed": False}
        consumed = AsyncMock(return_value=True)

        async def replay_result(*_args, **_kwargs):
            if state["completed"]:
                return ChatResponse(
                    intent="conversation",
                    message="complete",
                    idempotent_replay=True,
                )
            return None

        async def generate_response(*_args, **_kwargs):
            await asyncio.sleep(0.05)
            state["completed"] = True
            return ChatResponse(intent="conversation", message="complete")

        def make_request():
            return Request(
                {
                    "type": "http",
                    "http_version": "1.1",
                    "method": "POST",
                    "scheme": "http",
                    "path": "/api/ai/chat",
                    "raw_path": b"/api/ai/chat",
                    "query_string": b"",
                    "headers": [],
                    "client": ("127.0.0.1", 1),
                    "server": ("test", 80),
                    "state": {"request_id": str(uuid.uuid4())},
                }
            )

        async def send():
            async with self.mk() as session:
                return await ai_routers.chat_with_ai_route(
                    ChatRequest(message="synthetic", idempotency_key=key),
                    make_request(),
                    db=session,
                    current_user=user,
                )

        with patch.object(
            ai_routers,
            "ai_processing_allowed",
            new=AsyncMock(return_value=MemoryAccess(True, "ok")),
        ), patch.object(
            ai_service,
            "get_idempotent_chat_response",
            new=AsyncMock(side_effect=replay_result),
        ), patch.object(
            ai_service, "consume_usage", new=consumed
        ), patch.object(
            ai_service,
            "handle_chat",
            new=AsyncMock(side_effect=generate_response),
        ):
            responses = await asyncio.gather(send(), send())

        self.assertEqual(consumed.await_count, 1)
        self.assertEqual(
            sum(response.idempotent_replay for response in responses), 1
        )
        self.assertEqual(
            sum(response.message == "complete" for response in responses), 2
        )

    async def test_concurrent_consume_at_cap_admits_exactly_one(self):
        temp_user = uuid.uuid4()
        self.temp_users.append(temp_user)
        async with self.mk() as session:
            await set_request_user(session, temp_user)
            # Raw insert: at head, users.dnd_bypass_enabled is NOT NULL with
            # no default and the ORM model does not map it, so User(id=...)
            # cannot insert. (Model/schema drift, flagged in the report.)
            await session.execute(
                text("INSERT INTO users (id, dnd_bypass_enabled) VALUES (:id, false)"),
                {"id": temp_user},
            )
            await session.commit()
            await set_request_user(session, temp_user)
            session.add(
                AIUsageLog(
                    user_id=temp_user,
                    usage_date=date.today(),
                    request_count=ai_service.DAILY_AI_LIMIT - 1,
                )
            )
            await session.commit()

        async def worker():
            async with self.mk() as session:
                await set_request_user(session, temp_user)
                return await ai_service.consume_usage(session, temp_user)

        results = await asyncio.gather(*[worker() for _ in range(5)])
        admitted = sum(1 for ok in results if ok)
        self.assertEqual(admitted, 1, f"expected exactly 1 admission, got {results}")

        async with self.mk() as session:
            await set_request_user(session, temp_user)
            row = (
                await session.execute(
                    select(AIUsageLog).where(
                        AIUsageLog.user_id == temp_user,
                        AIUsageLog.usage_date == date.today(),
                    )
                )
            ).scalar_one()
            self.assertEqual(row.request_count, ai_service.DAILY_AI_LIMIT)


if __name__ == "__main__":
    unittest.main()
