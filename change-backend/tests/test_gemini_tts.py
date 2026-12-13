import base64
import io
import json
import os
import unittest
import uuid
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from fastapi import HTTPException  # noqa: E402
from starlette.requests import Request  # noqa: E402

from app.ai import gemini, routers  # noqa: E402
from app.ai.schemas import GeminiTtsRequest  # noqa: E402
from main import app  # noqa: E402
from app.memory.policy import MemoryAccess  # noqa: E402


def wav_bytes():
    output = io.BytesIO()
    with wave.open(output, "wb") as audio_file:
        audio_file.setnchannels(1)
        audio_file.setsampwidth(2)
        audio_file.setframerate(24000)
        audio_file.writeframes(b"\x00\x00" * 2400)
    return output.getvalue()


class FakeResponse:
    def __init__(self, body, status_code=200):
        self.body = body
        self.status_code = status_code
        self.is_error = status_code >= 400
        self.text = json.dumps(body)
        self.content = self.text.encode()

    def json(self):
        return self.body


class FakeHttpClient:
    def __init__(self, response=None, error=None, **_kwargs):
        self.response = response
        self.error = error
        self.request = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def post(self, url, *, headers, json):
        self.request = (url, headers, json)
        if self.error:
            raise self.error
        return self.response


class GeminiTtsRegistrationTests(unittest.TestCase):
    def test_application_openapi_registers_tts_and_chat_under_same_prefix(self):
        paths = app.openapi()["paths"]
        self.assertIn("/api/ai/tts", paths)
        self.assertIn("/api/ai/chat", paths)


class GeminiTtsGenerationTests(unittest.IsolatedAsyncioTestCase):
    async def test_uses_server_key_v1beta_model_and_extracts_wav_metrics(self):
        audio = wav_bytes()
        client = FakeHttpClient(FakeResponse({
            "steps": [{
                "type": "model_output",
                "content": [{"type": "audio", "data": base64.b64encode(audio).decode()}],
            }],
        }))

        with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}), patch.object(
            gemini.httpx, "AsyncClient", return_value=client
        ), self.assertLogs("app.ai.gemini", level="INFO") as captured:
            result = await gemini.generate_tts_audio("Synthetic sample.", "english")

        url, headers, body = client.request
        self.assertEqual(url, "https://generativelanguage.googleapis.com/v1beta/interactions")
        self.assertEqual(headers["x-goog-api-key"], "server-only-test-key")
        self.assertEqual(body["model"], "gemini-3.8-flash-lite-tts")
        self.assertEqual(body["generation_config"]["speech_config"], [{"voice": "Kore"}])
        self.assertEqual(body["input"][0]["content"][0]["text"], "Synthetic sample.")
        self.assertEqual(result["audio_base64"], base64.b64encode(audio).decode())
        self.assertEqual(result["duration_ms"], 100)
        log_output = "\n".join(captured.output)
        self.assertIn("status=200", log_output)
        self.assertIn("audio_format=wav", log_output)
        self.assertIn("sample_rate_hz=24000", log_output)

    async def test_upstream_failure_logs_redacted_status_and_error_body(self):
        private_text = "Synthetic private text to redact."
        private_key = "server-only-test-key"
        client = FakeHttpClient(FakeResponse({
            "error": {
                "code": 404,
                "status": "NOT_FOUND",
                "message": f"Model unavailable for {private_text}; key={private_key}",
            },
        }, status_code=404))

        with patch.dict(os.environ, {"GEMINI_API_KEY": private_key}), patch.object(
            gemini.httpx, "AsyncClient", return_value=client
        ), self.assertLogs("app.ai.gemini", level="WARNING") as captured:
            with self.assertRaises(gemini.GeminiTtsError) as raised:
                await gemini.generate_tts_audio(private_text, "english")

        self.assertEqual(raised.exception.status_code, 502)
        log_output = "\n".join(captured.output)
        self.assertIn("status=404", log_output)
        self.assertIn("NOT_FOUND", log_output)
        self.assertIn("[REDACTED_INPUT]", log_output)
        self.assertIn("[REDACTED_API_KEY]", log_output)
        self.assertNotIn(private_text, log_output)
        self.assertNotIn(private_key, log_output)

    async def test_missing_server_key_fails_without_request(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(gemini.GeminiTtsError) as raised:
                await gemini.generate_tts_audio("Synthetic sample.", "english")
        self.assertEqual(raised.exception.status_code, 503)

    async def test_provider_timeout_is_classified(self):
        client = FakeHttpClient(error=gemini.httpx.TimeoutException("timed out"))
        with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}), patch.object(
            gemini.httpx, "AsyncClient", return_value=client
        ):
            with self.assertRaises(gemini.GeminiTtsError) as raised:
                await gemini.generate_tts_audio("Synthetic sample.", "english")
        self.assertEqual(raised.exception.status_code, 504)


class GeminiTtsRoutePrivacyTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def request():
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/ai/tts",
            "headers": [],
            "client": ("192.0.2.10", 1234),
        }
        request = Request(scope)
        request.state.request_id = str(uuid.uuid4())
        return request

    async def test_route_requires_existing_ai_processing_consent(self):
        with patch.object(
            routers,
            "ai_processing_allowed",
            new=AsyncMock(return_value=MemoryAccess(False, "consent_off")),
        ), patch.object(gemini, "generate_tts_audio", new=AsyncMock()) as generate:
            with self.assertRaises(HTTPException) as raised:
                await routers.generate_tts_route(
                    GeminiTtsRequest(text="Synthetic sample."),
                    self.request(),
                    object(),
                    SimpleNamespace(id=uuid.uuid4()),
                )
        self.assertEqual(raised.exception.status_code, 403)
        generate.assert_not_awaited()

    async def test_route_passes_only_text_and_language_mode_to_generator(self):
        expected = {
            "audio_base64": base64.b64encode(wav_bytes()).decode(),
            "model": "gemini-3.8-flash-lite-tts",
            "voice": "Kore",
            "locale": "en (requested)",
            "duration_ms": 100,
        }
        with patch.object(
            routers,
            "ai_processing_allowed",
            new=AsyncMock(return_value=MemoryAccess(True, "ok")),
        ), patch.object(
            routers,
            "lock_ai_processing_access",
            new=AsyncMock(return_value=MemoryAccess(True, "ok")),
        ), patch.object(
            gemini, "generate_tts_audio", new=AsyncMock(return_value=expected)
        ) as generate:
            response = await routers.generate_tts_route(
                GeminiTtsRequest(text="Synthetic sample.", language_mode="english"),
                self.request(),
                object(),
                SimpleNamespace(id=uuid.uuid4()),
            )
        generate.assert_awaited_once_with("Synthetic sample.", "english")
        self.assertEqual(response, expected)


if __name__ == "__main__":
    unittest.main()
