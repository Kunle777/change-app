import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://127.0.0.1:5432/change_app_test",
)

from fastapi.responses import JSONResponse  # noqa: E402
from starlette.requests import Request  # noqa: E402

import main  # noqa: E402
from app.db_context import RLSAwareSession  # noqa: E402
from app.request_metrics import (  # noqa: E402
    note_query,
    query_count,
    reset_query_count,
)


def _request(path="/health", route_path=None, headers=None):
    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "query_string": b"",
        "headers": headers or [],
        "server": ("testserver", 80),
        "scheme": "http",
    }
    if route_path is not None:
        scope["route"] = SimpleNamespace(path=route_path)
    return Request(scope)


async def _ok_response(request):
    return JSONResponse({"status": "ok"})


class QueryCounterTests(unittest.TestCase):
    def test_count_starts_at_zero_and_resets(self):
        reset_query_count()
        self.assertEqual(query_count(), 0)
        note_query()
        note_query()
        self.assertEqual(query_count(), 2)
        reset_query_count()
        self.assertEqual(query_count(), 0)


class SessionCounterTests(unittest.IsolatedAsyncioTestCase):
    async def test_execute_increments_the_counter(self):
        reset_query_count()
        session = RLSAwareSession()
        with patch(
            "sqlalchemy.ext.asyncio.AsyncSession.execute",
            new=AsyncMock(return_value=SimpleNamespace()),
        ):
            await session.execute("SELECT 1")
            await session.execute("SELECT 2")
        self.assertEqual(query_count(), 2)

    async def test_refresh_increments_the_counter(self):
        reset_query_count()
        session = RLSAwareSession()
        with patch(
            "sqlalchemy.ext.asyncio.AsyncSession.refresh",
            new=AsyncMock(return_value=None),
        ):
            await session.refresh(object())
        self.assertEqual(query_count(), 1)

    async def test_scalar_and_scalars_increment_the_counter(self):
        # AsyncSession convenience methods bypass execute(), so they are
        # counted explicitly.
        reset_query_count()
        session = RLSAwareSession()
        with (
            patch(
                "sqlalchemy.ext.asyncio.AsyncSession.scalar",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "sqlalchemy.ext.asyncio.AsyncSession.scalars",
                new=AsyncMock(return_value=[]),
            ),
        ):
            await session.scalar("SELECT 1")
            await session.scalars("SELECT 1")
        self.assertEqual(query_count(), 2)


class TimingMiddlewareTests(unittest.IsolatedAsyncioTestCase):
    async def test_sets_timing_and_request_id_headers(self):
        response = await main.log_requests(_request(), _ok_response)

        self.assertIn("X-Request-ID", response.headers)
        self.assertRegex(response.headers["X-Response-Time-MS"], r"^\d+(\.\d+)?$")

    async def test_accepts_a_valid_provided_request_id(self):
        request = _request(headers=[(b"x-request-id", b"req-9")])

        response = await main.log_requests(request, _ok_response)

        self.assertEqual(response.headers["X-Request-ID"], "req-9")

    async def test_logs_route_template_instead_of_raw_identifiers(self):
        request = _request("/api/tasks/3fa85f64-5717-4562-b3fc-2c963f66afa6", "/api/tasks/{task_id}")

        with self.assertLogs("change_backend", level="INFO") as captured:
            await main.log_requests(request, _ok_response)

        line = "\n".join(captured.output)
        self.assertIn("/api/tasks/{task_id}", line)
        self.assertNotIn("3fa85f64", line)
        self.assertIn("queries=0", line)

    async def test_slow_requests_emit_a_warning(self):
        request = _request("/health", "/health")

        with (
            patch.object(main, "SLOW_REQUEST_MS", -1),
            self.assertLogs("change_backend", level="WARNING") as captured,
        ):
            await main.log_requests(request, _ok_response)

        self.assertIn("SLOW", "\n".join(captured.output))


if __name__ == "__main__":
    unittest.main()
