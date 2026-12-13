import os
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from google.api_core.exceptions import ServiceUnavailable  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402
from starlette.requests import Request  # noqa: E402

from app.ai import service as ai_service  # noqa: E402
from app.ai.errors import (  # noqa: E402
    AIRequestError,
    InvalidModelResponse,
    classify_ai_failure,
)
from app.ai.gemini import provider_identity_answer  # noqa: E402
from app.braindump import routers as braindump_routers  # noqa: E402
from app.braindump import service as braindump_service  # noqa: E402
from app.tasks import routers as tasks_routers  # noqa: E402
from app.tasks import service as tasks_service  # noqa: E402


class CodedProviderError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class AIErrorClassificationTests(unittest.TestCase):
    def test_quota_and_rate_limiting_are_distinct(self):
        quota = classify_ai_failure(CodedProviderError(429, "quota exhausted"))
        rate = classify_ai_failure(CodedProviderError(429, "too many requests"))
        self.assertEqual(quota.code, "provider_quota")
        self.assertEqual(rate.code, "provider_rate_limit")
        self.assertNotIn("quota", rate.message.lower())

    def test_invalid_key_and_provider_outage_are_safe(self):
        auth = classify_ai_failure(CodedProviderError(400, "Invalid API key: private"))
        outage = classify_ai_failure(CodedProviderError(503, "provider stack trace"))
        self.assertEqual(auth.code, "provider_auth")
        self.assertEqual(outage.code, "provider_outage")
        self.assertNotIn("private", auth.message)
        self.assertNotIn("stack trace", outage.message)

    def test_network_timeout_database_and_invalid_model_are_distinct(self):
        self.assertEqual(classify_ai_failure(TimeoutError("secret")).code, "request_timeout")
        self.assertEqual(classify_ai_failure(ConnectionError("secret")).code, "network_error")
        database = OperationalError("select secret", {}, Exception("db secret"))
        self.assertEqual(classify_ai_failure(database).code, "database_error")
        invalid = classify_ai_failure(InvalidModelResponse("raw response"))
        self.assertEqual(invalid.code, "invalid_model_response")
        self.assertNotIn("raw response", invalid.message)

    def test_provider_identity_uses_runtime_model_configuration(self):
        with patch.dict(os.environ, {"GEMINI_MODEL": "gemini-2.5-flash"}):
            answer = provider_identity_answer("Are you Claude?")
        self.assertIn("Google's Gemini", answer)
        self.assertIn("gemini-2.5-flash", answer)

    def test_provider_identity_recognizes_built_on_question_and_missing_model(self):
        with patch.dict(os.environ, {}, clear=True):
            answer = provider_identity_answer("What model are you built on?")
        self.assertIn("can't verify", answer)
        self.assertNotIn("Gemini", answer)

    def test_provider_identity_recognizes_requested_phrases(self):
        with patch.dict(os.environ, {"GEMINI_MODEL": "gemini-2.5-flash"}):
            for question in (
                "Which AI provider powers you?",
                "Are you using Gemini or Claude?",
                "Which model are you built on?",
                "What model are you built on?",
            ):
                with self.subTest(question=question):
                    answer = provider_identity_answer(question)
                    self.assertIn("Google's Gemini", answer)
                    self.assertIn("gemini-2.5-flash", answer)
                    self.assertIn("doesn't by itself confirm", answer)

    def test_provider_identity_handles_empty_sanitized_model_configuration(self):
        with patch.dict(os.environ, {"GEMINI_MODEL": "!!!"}):
            answer = provider_identity_answer("Which provider powers you?")
        self.assertIn("can't verify", answer)
        self.assertNotIn("Gemini", answer)


def _routed_request(path="/api/tasks/x/breakdown"):
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": path,
            "headers": [],
            "client": ("testclient", 5000),
        }
    )
    request.state.request_id = "req-test"
    return request


def _failing_db():
    return SimpleNamespace(
        execute=AsyncMock(
            return_value=SimpleNamespace(first=lambda: (True, True))
        ),
        commit=AsyncMock(),
        rollback=AsyncMock(),
    )


class AIRouteOutageMappingTests(unittest.IsolatedAsyncioTestCase):
    """Provider failures on generation routes map to structured errors.

    Regression: breakdown returned a bare 500 when Gemini was
    unavailable; every generation route now classifies through the same
    AIRequestError path as chat.
    """

    async def test_breakdown_maps_provider_outage_to_503(self):
        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone=None)
        boom = ServiceUnavailable("503 This model is experiencing high demand")
        with (
            patch.object(
                tasks_routers, "_resolve_task_id", new=AsyncMock(return_value=user.id)
            ),
            patch.object(
                tasks_routers,
                "ai_processing_allowed",
                new=AsyncMock(return_value=SimpleNamespace(allowed=True)),
            ),
            patch.object(
                ai_service, "consume_usage", new=AsyncMock(return_value=True)
            ),
            patch.object(
                tasks_service,
                "breakdown_task",
                new=AsyncMock(side_effect=boom),
            ),
        ):
            with self.assertRaises(AIRequestError) as raised:
                await tasks_routers.breakdown_task_route(
                    "opaque-ref", _routed_request(), _failing_db(), user
                )
        self.assertEqual(raised.exception.info.code, "provider_outage")
        self.assertEqual(raised.exception.info.status_code, 503)
        self.assertNotIn("high demand", raised.exception.info.message)

    async def test_breakdown_keeps_not_found_on_missing_task(self):
        from fastapi import HTTPException as FastAPIHTTPException

        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone=None)
        with (
            patch.object(
                tasks_routers, "_resolve_task_id", new=AsyncMock(return_value=user.id)
            ),
            patch.object(
                tasks_routers,
                "ai_processing_allowed",
                new=AsyncMock(return_value=SimpleNamespace(allowed=True)),
            ),
            patch.object(
                ai_service, "consume_usage", new=AsyncMock(return_value=True)
            ),
            patch.object(
                tasks_service,
                "breakdown_task",
                new=AsyncMock(side_effect=ValueError("Task not found")),
            ),
        ):
            with self.assertRaises(FastAPIHTTPException) as raised:
                await tasks_routers.breakdown_task_route(
                    "opaque-ref", _routed_request(), _failing_db(), user
                )
        self.assertEqual(raised.exception.status_code, 404)

    async def test_voice_parse_maps_provider_outage_to_503(self):
        user = SimpleNamespace(id=uuid.uuid4())
        payload = SimpleNamespace(transcript="hello", today="2026-12-12")
        boom = ServiceUnavailable("503 This model is experiencing high demand")
        with (
            patch.object(
                tasks_routers,
                "ai_processing_allowed",
                new=AsyncMock(return_value=SimpleNamespace(allowed=True)),
            ),
            patch.object(
                ai_service, "consume_usage", new=AsyncMock(return_value=True)
            ),
            patch.object(
                tasks_routers,
                "parse_voice_task",
                new=AsyncMock(side_effect=boom),
            ),
        ):
            with self.assertRaises(AIRequestError) as raised:
                await tasks_routers.parse_voice_task_route(
                    payload, _routed_request("/api/tasks/parse-voice"),
                    _failing_db(), user,
                )
        self.assertEqual(raised.exception.info.code, "provider_outage")
        self.assertEqual(raised.exception.info.status_code, 503)

    async def test_dump_parse_maps_provider_outage_to_503(self):
        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone=None)
        boom = ServiceUnavailable("503 This model is experiencing high demand")
        with (
            patch.object(
                braindump_routers,
                "ai_processing_allowed",
                new=AsyncMock(return_value=SimpleNamespace(allowed=True)),
            ),
            patch.object(
                ai_service, "consume_usage", new=AsyncMock(return_value=True)
            ),
            patch.object(
                braindump_service,
                "parse_dump",
                new=AsyncMock(side_effect=boom),
            ),
        ):
            with self.assertRaises(AIRequestError) as raised:
                await braindump_routers.parse_dump_route(
                    uuid.uuid4(), _routed_request("/api/braindump/x/parse"),
                    _failing_db(), user,
                )
        self.assertEqual(raised.exception.info.code, "provider_outage")
        self.assertEqual(raised.exception.info.status_code, 503)

    async def test_dump_parse_keeps_sanitized_502_for_model_errors(self):
        from fastapi import HTTPException as FastAPIHTTPException

        user = SimpleNamespace(id=uuid.uuid4(), last_active_timezone=None)
        with (
            patch.object(
                braindump_routers,
                "ai_processing_allowed",
                new=AsyncMock(return_value=SimpleNamespace(allowed=True)),
            ),
            patch.object(
                ai_service, "consume_usage", new=AsyncMock(return_value=True)
            ),
            patch.object(
                braindump_service,
                "parse_dump",
                new=AsyncMock(
                    side_effect=ValueError("AI task parsing is temporarily unavailable")
                ),
            ),
        ):
            with self.assertRaises(FastAPIHTTPException) as raised:
                await braindump_routers.parse_dump_route(
                    uuid.uuid4(), _routed_request("/api/braindump/x/parse"),
                    _failing_db(), user,
                )
        self.assertEqual(raised.exception.status_code, 502)
        self.assertEqual(
            raised.exception.detail, "AI task parsing is temporarily unavailable"
        )


if __name__ == "__main__":
    unittest.main()
