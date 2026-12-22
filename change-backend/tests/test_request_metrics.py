import asyncio
import base64
import json
import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://127.0.0.1:5432/change_app_test",
)

import jwt  # noqa: E402
from sqlalchemy import Integer, create_engine, event, text  # noqa: E402
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column  # noqa: E402
from starlette.middleware import Middleware  # noqa: E402
from starlette.middleware.base import BaseHTTPMiddleware  # noqa: E402
from starlette.responses import StreamingResponse  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.routing import Route  # noqa: E402

from app.request_metrics import (  # noqa: E402
    InstrumentedQueuePool,
    RequestMetricsMiddleware,
    instrument_engine,
    record_auth_timing,
    record_chat_timing,
)


class MetricsBase(DeclarativeBase):
    pass


class Item(MetricsBase):
    __tablename__ = "request_metrics_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)


class RequestMetricsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine(
            "sqlite://",
            poolclass=InstrumentedQueuePool,
            pool_size=1,
            max_overflow=0,
            connect_args={"check_same_thread": False},
        )
        instrument_engine(cls.engine)

        @event.listens_for(cls.engine, "connect")
        def register_sleep_function(dbapi_connection, connection_record):
            dbapi_connection.create_function(
                "metrics_sleep",
                1,
                lambda delay: (time.sleep(delay) or 1),
            )

        MetricsBase.metadata.create_all(cls.engine)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        self.sql_requested = False
        self.flush_started = threading.Event()
        self.auth_token = None

    async def _make_app(self):
        async def route(request):
            if self.auth_token is None:
                record_auth_timing(
                    auth_total_ms=3.75,
                    auth_verify_ms=2.5,
                    jwks_lookup_ms=1.25,
                )
            else:
                from app.users import security

                security.decode_supabase_token(self.auth_token)
            if self.sql_requested:
                await asyncio.to_thread(self._flush_item)

            async def body():
                yield b"first"
                yield b"second"

            return StreamingResponse(body(), media_type="text/plain")

        async def pass_through(request, call_next):
            return await call_next(request)

        app = Starlette(
            routes=[Route("/items/{item_id}", route)],
            middleware=[Middleware(BaseHTTPMiddleware, dispatch=pass_through)],
        )
        return RequestMetricsMiddleware(app, router=app.router)

    def _flush_item(self):
        self.flush_started.set()
        with Session(self.engine) as session:
            session.add(Item())
            session.flush()
            session.execute(text("SELECT metrics_sleep(:delay)"), {"delay": 0.04})
            session.commit()

    async def _request(self, app, *, send_delay=0.0, request_id=None):
        messages = []
        request_sent = False

        async def receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await asyncio.sleep(10)
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.body" and send_delay:
                await asyncio.sleep(send_delay)
            messages.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/items/42",
            "raw_path": b"/items/42",
            "query_string": b"",
            "headers": (
                []
                if request_id is None
                else [(b"x-request-id", request_id.encode("ascii"))]
            ),
            "server": ("testserver", 80),
            "client": ("127.0.0.1", 50000),
        }
        await app(scope, receive, send)
        return messages

    async def test_chat_stage_timing_is_logged_per_request(self):
        async def route(request):
            record_chat_timing(coaching_ms=12.5, model_ms=3450.25)
            return StreamingResponse(
                iter([b"done"]), media_type="text/plain"
            )

        app = RequestMetricsMiddleware(
            Starlette(routes=[Route("/items/{item_id}", route)])
        )
        with self.assertLogs("change_backend", level="INFO") as captured:
            await self._request(app)

        log = "\n".join(captured.output)
        self.assertIn("chat_coaching_ms=12.50", log)
        self.assertIn("chat_model_ms=3450.25", log)

    def test_chat_timing_is_a_noop_without_request_metrics(self):
        record_chat_timing(coaching_ms=1.0, model_ms=2.0)

    async def test_sqlalchemy_counts_flush_and_pool_activity_across_middleware_task(
        self,
    ):
        self.sql_requested = True
        app = await self._make_app()

        with self.assertLogs("change_backend", level="INFO") as captured:
            messages = await self._request(app)

        log = "\n".join(captured.output)
        self.assertIn("sql_queries=2", log)
        self.assertIn("pool_checkouts=1", log)
        self.assertIn("pool_checkins=1", log)
        self.assertIn("sql_ms=", log)
        sql_ms = float(log.split("sql_ms=")[1].split()[0])
        self.assertGreaterEqual(sql_ms, 30)
        self.assertIn("pool_checkout_ms=", log)
        self.assertIn("pool_connection_held_ms=", log)
        held_ms = float(log.split("pool_connection_held_ms=")[1].split()[0])
        self.assertGreater(held_ms, 0)
        self.assertNotIn("metrics_sleep", log)
        headers = dict(messages[0]["headers"])
        self.assertIn(b"x-request-id", headers)
        self.assertIn(b"x-response-start-time-ms", headers)
        self.assertNotIn(b"x-response-time-ms", headers)

    async def test_pool_checkout_measurement_includes_waiting_for_a_connection(self):
        acquired = threading.Event()
        release = threading.Event()

        def hold_connection():
            connection = self.engine.connect()
            acquired.set()
            release.wait(timeout=2)
            connection.close()

        holder = threading.Thread(target=hold_connection)
        holder.start()
        self.assertTrue(acquired.wait(timeout=1))
        self.sql_requested = True
        app = await self._make_app()

        try:
            with self.assertLogs("change_backend", level="INFO") as captured:
                request = asyncio.create_task(self._request(app))
                self.assertTrue(
                    await asyncio.to_thread(self.flush_started.wait, timeout=1)
                )
                await asyncio.sleep(0.15)
                release.set()
                await request
        finally:
            release.set()
            holder.join(timeout=1)

        log = "\n".join(captured.output)
        checkout_ms = float(log.split("pool_checkout_max_ms=")[1].split()[0])
        self.assertGreaterEqual(checkout_ms, 30)

    async def test_response_body_timing_includes_final_asgi_send(self):
        app = await self._make_app()

        with self.assertLogs("change_backend", level="INFO") as captured:
            await self._request(app, send_delay=0.03)

        log = "\n".join(captured.output)
        body_ms = float(log.split("response_body_ms=")[1].split()[0])
        self.assertGreaterEqual(body_ms, 45)
        self.assertIn("body_complete=True", log)

    async def test_valid_request_id_is_preserved(self):
        app = await self._make_app()

        messages = await self._request(app, request_id="local-request-42")

        headers = dict(messages[0]["headers"])
        self.assertEqual(headers[b"x-request-id"], b"local-request-42")

    async def test_endpoint_and_auth_metrics_are_logged_without_sensitive_data(self):
        app = await self._make_app()

        with self.assertLogs("change_backend", level="INFO") as captured:
            messages = await self._request(app)

        log = "\n".join(captured.output)
        self.assertIn("GET /items/{item_id}", log)
        self.assertIn("auth_ms=3.75", log)
        self.assertIn("auth_verify_ms=2.50", log)
        self.assertIn("jwks_lookup_ms=1.25", log)
        self.assertNotIn("/items/42", log)
        self.assertEqual(
            len([m for m in messages if m["type"] == "http.response.body"]),
            3,
        )

    async def test_jwt_authentication_timing_uses_local_token_without_jwks_network(self):
        from app.users import security

        key = "metrics-test-key-for-local-test-only"
        self.auth_token = jwt.encode(
            {"aud": "authenticated"},
            key,
            algorithm="HS256",
        )
        app = await self._make_app()

        with (
            patch.object(security, "SUPABASE_JWT_SECRET", key),
            self.assertLogs("change_backend", level="INFO") as captured,
        ):
            await self._request(app)

        log = "\n".join(captured.output)
        self.assertRegex(log, r"auth_ms=\d+\.\d+")
        self.assertRegex(log, r"auth_verify_ms=\d+\.\d+")
        self.assertIn("jwks_lookup_ms=0.00", log)
        self.assertNotIn(key, log)

    async def test_jwks_lookup_is_measured_separately_without_network(self):
        from app.users import security

        def segment(value):
            encoded = base64.urlsafe_b64encode(json.dumps(value).encode()).decode()
            return encoded.rstrip("=")

        self.auth_token = ".".join(
            [
                segment({"alg": "ES256", "typ": "JWT"}),
                segment({"aud": "authenticated"}),
                "local-signature",
            ]
        )
        app = await self._make_app()

        class FakeJWKSClient:
            def get_signing_key_from_jwt(self, token):
                time.sleep(0.03)
                return SimpleNamespace(key="local-unused-key")

        with (
            patch.object(security, "_jwks_client", FakeJWKSClient()),
            patch.object(
                security.pyjwt,
                "decode",
                return_value={"aud": "authenticated"},
            ),
            self.assertLogs("change_backend", level="INFO") as captured,
        ):
            await self._request(app)

        log = "\n".join(captured.output)
        jwks_ms = float(log.split("jwks_lookup_ms=")[1].split()[0])
        auth_ms = float(log.split("auth_ms=")[1].split()[0])
        self.assertGreaterEqual(jwks_ms, 25)
        self.assertGreaterEqual(auth_ms, jwks_ms)
        self.assertNotIn("local-unused-key", log)


if __name__ == "__main__":
    unittest.main()
