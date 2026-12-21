import asyncio
import base64
import io
import json
import os
import time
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

    async def aread(self):
        return self.content


class FakeStreamingResponse:
    def __init__(self, lines, status_code=200):
        self.lines = lines
        self.status_code = status_code
        self.is_error = status_code >= 400
        self.content = b""
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        self.closed = True

    async def aread(self):
        return self.content

    def json(self):
        return {}

    async def aiter_lines(self):
        for line in self.lines:
            yield line


class FakeHttpClient:
    def __init__(self, response=None, error=None, **_kwargs):
        self.response = response
        self.error = error
        self.request = None
        self.stream_response = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def post(self, url, *, headers, json):
        self.request = (url, headers, json)
        if self.error:
            raise self.error
        return self.response

    def stream(self, method, url, *, headers, json):
        self.request = (url, headers, json)
        return self.stream_response

    async def aclose(self):
        return None


class GeminiTtsRegistrationTests(unittest.TestCase):
    def test_application_openapi_registers_tts_and_chat_under_same_prefix(self):
        paths = app.openapi()["paths"]
        self.assertIn("/api/ai/tts", paths)
        self.assertIn("/api/ai/tts/stream-ticket", paths)
        self.assertIn("/api/ai/tts/stream/{ticket}", paths)
        self.assertIn("/api/ai/chat", paths)


class GeminiTtsGenerationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await gemini.close_tts_http_client()

    async def asyncTearDown(self):
        await gemini.close_tts_http_client()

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

    async def test_tts_styles_carry_no_vocal_expression_direction(self):
        """Remediation §7B: reported laughter cannot come from the TTS style."""
        seen = {}
        for mode in ("english", "pidgin", "follow-me"):
            audio = wav_bytes()
            client = FakeHttpClient(FakeResponse({
                "steps": [{
                    "type": "model_output",
                    "content": [{"type": "audio", "data": base64.b64encode(audio).decode()}],
                }],
            }))
            with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}), patch.object(
                gemini.httpx, "AsyncClient", return_value=client
            ):
                await gemini.generate_tts_audio("Synthetic sample.", mode)
            await gemini.close_tts_http_client()
            _, _, body = client.request
            style = body["input"][0]["content"][0]["annotations"][0]["style"]
            for token in ("laugh", "giggle", "chuckle", "sigh", "whisper", "cry", "shout"):
                self.assertNotIn(token, style.lower())
            seen[mode] = style
        self.assertEqual(
            seen,
            {
                "english": "Speak clearly and warmly in English.",
                "pidgin": "Preserve Nigerian Pidgin phrasing when it appears in the text.",
                "follow-me": "Match the language and dialect used in the text.",
            },
        )

    async def test_provider_timeout_is_classified(self):
        client = FakeHttpClient(error=gemini.httpx.TimeoutException("timed out"))
        with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}), patch.object(
            gemini.httpx, "AsyncClient", return_value=client
        ):
            with self.assertRaises(gemini.GeminiTtsError) as raised:
                await gemini.generate_tts_audio("Synthetic sample.", "english")
        self.assertEqual(raised.exception.status_code, 504)


class GeminiTtsStreamingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await gemini.close_tts_http_client()

    async def asyncTearDown(self):
        await gemini.close_tts_http_client()

    @staticmethod
    def audio_event(audio_bytes, **metadata):
        return {
            "event_type": "step.delta",
            "delta": {
                "type": "audio",
                "data": base64.b64encode(audio_bytes).decode(),
                "mime_type": "audio/l16",
                "sample_rate": 24000,
                "channels": 1,
                **metadata,
            },
        }

    @staticmethod
    def sse_lines(*events):
        return [
            line
            for event in events
            for line in (f"data: {json.dumps(event)}", "")
        ]

    async def test_streams_ordered_pcm_using_kore_and_expected_wire_format(self):
        client = FakeHttpClient()
        client.stream_response = FakeStreamingResponse(self.sse_lines(
            self.audio_event(b"\x01\x02"),
            self.audio_event(b"\x03\x04"),
            {
                "event_type": "interaction.completed",
                "interaction": {"status": "completed"},
            },
        ))
        with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}), patch.object(
            gemini.httpx, "AsyncClient", return_value=client
        ):
            chunks = [
                chunk
                async for chunk in gemini.stream_tts_audio_pcm(
                    "Synthetic sample.", "english"
                )
            ]

        url, headers, body = client.request
        self.assertEqual(url, "https://generativelanguage.googleapis.com/v1beta/interactions")
        self.assertEqual(headers["Accept"], "text/event-stream")
        self.assertEqual(headers["x-goog-api-key"], "server-only-test-key")
        self.assertTrue(body["stream"])
        self.assertEqual(body["model"], "gemini-3.8-flash-lite-tts")
        self.assertEqual(body["generation_config"]["speech_config"], [{"voice": "Kore"}])
        self.assertEqual(
            body["response_format"],
            {"type": "audio", "mime_type": "audio/l16", "sample_rate": 24000},
        )
        self.assertEqual(chunks, [b"\x01\x02", b"\x03\x04"])
        self.assertTrue(client.stream_response.closed)

    async def test_first_audio_chunk_is_yielded_before_upstream_completes(self):
        gate = asyncio.Event()
        upstream_completed = asyncio.Event()

        class DelayedResponse(FakeStreamingResponse):
            async def aiter_lines(self):
                first = GeminiTtsStreamingTests.audio_event(b"\x01\x02")
                yield f"data: {json.dumps(first)}"
                yield ""
                await gate.wait()
                completed = {
                    "event_type": "interaction.completed",
                    "interaction": {"status": "completed"},
                }
                yield f"data: {json.dumps(completed)}"
                yield ""
                upstream_completed.set()

        client = FakeHttpClient()
        client.stream_response = DelayedResponse([])
        with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}), patch.object(
            gemini.httpx, "AsyncClient", return_value=client
        ):
            stream = gemini.stream_tts_audio_pcm("Synthetic sample.", "english")
            first_chunk = await asyncio.wait_for(stream.__anext__(), timeout=1)
            self.assertEqual(first_chunk, b"\x01\x02")
            self.assertFalse(upstream_completed.is_set())
            gate.set()
            with self.assertRaises(StopAsyncIteration):
                await stream.__anext__()
        self.assertTrue(upstream_completed.is_set())

    async def test_closing_client_stream_closes_the_gemini_response(self):
        client = FakeHttpClient()
        client.stream_response = FakeStreamingResponse(self.sse_lines(
            self.audio_event(b"\x01\x02"),
            {
                "event_type": "interaction.completed",
                "interaction": {"status": "completed"},
            },
        ))
        with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}), patch.object(
            gemini.httpx, "AsyncClient", return_value=client
        ):
            stream = gemini.stream_tts_audio_pcm("Synthetic sample.", "english")
            self.assertEqual(await stream.__anext__(), b"\x01\x02")
            await stream.aclose()
        self.assertTrue(client.stream_response.closed)

    async def test_stream_errors_before_and_after_first_audio_are_not_hidden(self):
        failed_event = {"event_type": "error", "error": {"message": "redacted"}}
        before_client = FakeHttpClient()
        before_client.stream_response = FakeStreamingResponse(
            self.sse_lines(failed_event)
        )
        after_client = FakeHttpClient()
        after_client.stream_response = FakeStreamingResponse(self.sse_lines(
            self.audio_event(b"\x01\x02"),
            failed_event,
        ))

        with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}), patch.object(
            gemini.httpx,
            "AsyncClient",
            side_effect=[before_client, after_client],
        ):
            with self.assertRaises(gemini.GeminiTtsError):
                await gemini.stream_tts_audio_pcm("Synthetic sample.", "english").__anext__()

            await gemini.close_tts_http_client()
            stream = gemini.stream_tts_audio_pcm("Synthetic sample.", "english")
            self.assertEqual(await stream.__anext__(), b"\x01\x02")
            with self.assertRaises(gemini.GeminiTtsError):
                await stream.__anext__()

        self.assertTrue(before_client.stream_response.closed)
        self.assertTrue(after_client.stream_response.closed)

    async def test_empty_and_malformed_audio_events_are_rejected(self):
        invalid_events = (
            self.audio_event(b""),
            {
                "event_type": "step.delta",
                "delta": {"type": "audio", "data": "not-base64"},
            },
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}):
            for event in invalid_events:
                client = FakeHttpClient()
                client.stream_response = FakeStreamingResponse(self.sse_lines(event))
                with patch.object(gemini.httpx, "AsyncClient", return_value=client):
                    with self.assertRaises(gemini.GeminiTtsError):
                        await gemini.stream_tts_audio_pcm(
                            "Synthetic sample.", "english"
                        ).__anext__()

    async def test_stream_ticket_is_encrypted_expiring_and_bound_to_user(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}):
            ticket = gemini.create_tts_stream_ticket(
                "Sensitive synthetic text.", "english", "user-1"
            )
            self.assertNotIn("Sensitive synthetic text.", ticket)
            self.assertEqual(
                gemini.read_tts_stream_ticket(ticket, "user-1"),
                ("Sensitive synthetic text.", "english"),
            )
            with self.assertRaises(gemini.GeminiTtsError):
                gemini.read_tts_stream_ticket(ticket, "user-2")
            with patch.object(
                gemini.time,
                "time",
                return_value=(
                    int(time.time()) + gemini.GEMINI_TTS_STREAM_TICKET_TTL_SECONDS + 1
                ),
            ), self.assertRaises(gemini.GeminiTtsError):
                gemini.read_tts_stream_ticket(ticket, "user-1")


class GeminiTtsStreamHardeningTests(unittest.IsolatedAsyncioTestCase):
    """Tampered tickets, unexpected wire formats, mid-stream failure paths."""

    async def test_tampered_ticket_rejected_without_user_text_leak(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}):
            ticket = gemini.create_tts_stream_ticket(
                "Tell me about Ada Lovelace", "english", "user-1"
            )
        tampered = ticket[:-4] + ("AAAA" if not ticket.endswith("AAAA") else "BBBB")
        self.assertNotIn("Ada Lovelace", tampered)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}):
            with self.assertRaises(gemini.GeminiTtsError) as raised:
                gemini.read_tts_stream_ticket(tampered, "user-1")
        self.assertEqual(raised.exception.status_code, 401)
        self.assertNotIn("Ada Lovelace", str(raised.exception))

    async def test_unexpected_audio_wire_format_rejected(self):
        cases = (
            {"mime_type": "audio/wav", "sample_rate": 24000, "channels": 1},
            {"mime_type": "audio/l16", "sample_rate": 16000, "channels": 1},
            {"mime_type": "audio/l16", "sample_rate": 24000, "channels": 2},
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}):
            for metadata in cases:
                client = FakeHttpClient()
                client.stream_response = FakeStreamingResponse(
                    GeminiTtsStreamingTests.sse_lines(
                        GeminiTtsStreamingTests.audio_event(b"\x01\x02", **metadata)
                    )
                )
                await gemini.close_tts_http_client()
                with patch.object(gemini.httpx, "AsyncClient", return_value=client):
                    with self.assertRaises(gemini.GeminiTtsError):
                        await gemini.stream_tts_audio_pcm(
                            "Synthetic sample.", "english"
                        ).__anext__()

    async def test_midstream_disconnect_closes_upstream_without_error(self):
        chunks = [b"\x01\x02", b"\x03\x04", b"\x05\x06"]

        async def audio_stream():
            try:
                for chunk in chunks:
                    yield chunk
            finally:
                audio_stream.closed = True

        body = routers._wav_stream_body(b"\x00\x00", audio_stream(), "req-mid-disconnect")
        header = await body.__anext__()
        self.assertTrue(header.startswith(b"RIFF"))
        await body.__anext__()
        await body.aclose()
        self.assertTrue(audio_stream.closed)

    async def test_upstream_error_after_partial_audio_logs_status_then_propagates(self):
        async def audio_stream():
            yield b"\x01\x02"
            raise gemini.GeminiTtsError("boom", 502)

        closed = False

        async def closing_stream():
            nonlocal closed
            try:
                async for chunk in audio_stream():
                    yield chunk
            finally:
                closed = True

        body = routers._wav_stream_body(b"\x00\x00", closing_stream(), "req-mid-error")
        with self.assertLogs(level="WARNING") as logs:
            with self.assertRaises(gemini.GeminiTtsError):
                async for _ in body:
                    pass
        joined = "\n".join(logs.output)
        self.assertIn("status=502", joined)
        self.assertIn("req-mid-error", joined)
        self.assertTrue(closed)

    def test_unauthenticated_ticket_and_stream_requests_rejected(self):
        from fastapi.testclient import TestClient

        client = TestClient(app, raise_server_exceptions=False)
        ticket_response = client.post(
            "/api/ai/tts/stream-ticket", json={"text": "hello", "language_mode": "english"}
        )
        self.assertIn(ticket_response.status_code, (401, 403))
        stream_response = client.get("/api/ai/tts/stream/anything")
        self.assertIn(stream_response.status_code, (401, 403))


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

    async def test_stream_ticket_route_requires_consent_before_ticket_creation(self):
        user = SimpleNamespace(id=uuid.uuid4())
        with patch.object(
            routers,
            "ai_processing_allowed",
            new=AsyncMock(return_value=MemoryAccess(False, "consent_off")),
        ), patch.object(gemini, "create_tts_stream_ticket") as create_ticket:
            with self.assertRaises(HTTPException) as raised:
                await routers.create_tts_stream_ticket_route(
                    GeminiTtsRequest(text="Synthetic sample."),
                    self.request(),
                    object(),
                    user,
                )
        self.assertEqual(raised.exception.status_code, 403)
        create_ticket.assert_not_called()

    async def test_asgi_stream_delivers_audio_before_upstream_completes(self):
        upstream_continue = asyncio.Event()
        upstream_completed = asyncio.Event()
        client_disconnected = asyncio.Event()
        first_request_message = True
        user = SimpleNamespace(id=uuid.uuid4())
        request_id = str(uuid.uuid4())
        request_id_value = request_id

        async def audio_stream(_text, _language_mode, request_id=None):
            self.assertEqual(request_id, request_id_value)
            yield b"\x01\x02"
            await upstream_continue.wait()
            yield b"\x03\x04"
            upstream_completed.set()

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "method": "GET",
            "path": "/api/ai/tts/stream/encrypted-ticket",
            "headers": [],
            "client": ("192.0.2.10", 1234),
        }

        async def receive():
            nonlocal first_request_message
            if first_request_message:
                first_request_message = False
                return {"type": "http.request", "body": b"", "more_body": False}
            await client_disconnected.wait()
            return {"type": "http.disconnect"}

        request = Request(scope, receive)
        request.state.request_id = request_id
        with patch.object(
            gemini,
            "read_tts_stream_ticket",
            return_value=("Synthetic sample.", "english"),
        ), patch.object(
            routers,
            "lock_ai_processing_access",
            new=AsyncMock(return_value=MemoryAccess(True, "ok")),
        ), patch.object(
            gemini,
            "stream_tts_audio_pcm",
            side_effect=audio_stream,
        ):
            response = await routers.stream_tts_route(
                "encrypted-ticket",
                request,
                object(),
                user,
            )

        messages = []
        first_audio_sent = asyncio.Event()

        async def send(message):
            messages.append(message)
            if (
                message["type"] == "http.response.body"
                and message.get("body", b"").endswith(b"\x01\x02")
            ):
                first_audio_sent.set()

        response_task = asyncio.create_task(response(scope, receive, send))
        await asyncio.wait_for(first_audio_sent.wait(), timeout=1)
        self.assertFalse(upstream_completed.is_set())
        upstream_continue.set()
        await asyncio.wait_for(response_task, timeout=1)

        sent_body = b"".join(
            message.get("body", b"")
            for message in messages
            if message["type"] == "http.response.body"
        )
        self.assertEqual(
            sent_body,
            gemini.GEMINI_TTS_WAV_STREAM_HEADER + b"\x01\x02\x03\x04",
        )
        self.assertTrue(upstream_completed.is_set())

    async def test_disconnect_before_first_audio_cancels_the_upstream_iterator(self):
        client_disconnected = asyncio.Event()
        upstream_cancelled = asyncio.Event()
        first_request_message = True
        user = SimpleNamespace(id=uuid.uuid4())
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/ai/tts/stream/encrypted-ticket",
            "headers": [],
            "client": ("192.0.2.10", 1234),
        }

        async def receive():
            nonlocal first_request_message
            if first_request_message:
                first_request_message = False
                return {"type": "http.request", "body": b"", "more_body": False}
            await client_disconnected.wait()
            return {"type": "http.disconnect"}

        async def audio_stream(_text, _language_mode, request_id=None):
            try:
                await asyncio.Event().wait()
                yield b"\x01\x02"
            finally:
                upstream_cancelled.set()

        request = Request(scope, receive)
        request.state.request_id = str(uuid.uuid4())
        with patch.object(
            gemini,
            "read_tts_stream_ticket",
            return_value=("Synthetic sample.", "english"),
        ), patch.object(
            routers,
            "lock_ai_processing_access",
            new=AsyncMock(return_value=MemoryAccess(True, "ok")),
        ), patch.object(
            gemini,
            "stream_tts_audio_pcm",
            side_effect=audio_stream,
        ):
            request_task = asyncio.create_task(routers.stream_tts_route(
                "encrypted-ticket",
                request,
                object(),
                user,
            ))
            await asyncio.sleep(0)
            client_disconnected.set()
            response = await asyncio.wait_for(request_task, timeout=1)

        self.assertEqual(response.status_code, 204)
        self.assertTrue(upstream_cancelled.is_set())


class GeminiTtsStreamTerminatorTests(unittest.IsolatedAsyncioTestCase):
    """The Interactions SSE stream ends with `event: done` / `data: [DONE]`.

    Regression coverage for the production failure where the terminal
    sentinel was fed to json.loads, aborting healthy streams after the
    first audio had already played.
    """

    def _stream_client(self, lines, status_code=200):
        client = FakeHttpClient()
        client.stream_response = FakeStreamingResponse(lines, status_code)
        return client

    async def _run_stream(self, client):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}):
            with patch.object(gemini.httpx, "AsyncClient", return_value=client):
                return [
                    chunk
                    async for chunk in gemini.stream_tts_audio_pcm(
                        "Synthetic sample.", "english"
                    )
                ]

    async def test_full_event_sequence_with_done_terminator_completes_cleanly(self):
        audio = GeminiTtsStreamingTests.audio_event
        lines = GeminiTtsStreamingTests.sse_lines(
            {"event_type": "interaction.created", "interaction": {"id": "itc_1"}},
            {"event_type": "interaction.status_update", "status": "in_progress"},
            {"event_type": "step.start", "step": {"type": "model_output"}},
            audio(b"\x01\x02"),
            {"event_type": "step.delta", "delta": {"type": "text", "text": "hi"}},
            audio(b"\x03\x04"),
            {"event_type": "step.stop"},
            {
                "event_type": "interaction.completed",
                "interaction": {"status": "completed"},
            },
        )
        lines += ["event: done", "data: [DONE]", ""]
        chunks = await self._run_stream(self._stream_client(lines))
        self.assertEqual(b"".join(chunks), b"\x01\x02\x03\x04")

    async def test_done_terminator_without_completion_still_fails_closed(self):
        audio = GeminiTtsStreamingTests.audio_event
        lines = GeminiTtsStreamingTests.sse_lines(audio(b"\x01\x02"))
        lines += ["data: [DONE]", ""]
        with self.assertRaises(gemini.GeminiTtsError) as raised:
            await self._run_stream(self._stream_client(lines))
        self.assertIn("incomplete audio", str(raised.exception).lower())

    async def test_non_json_payload_other_than_done_still_rejected(self):
        audio = GeminiTtsStreamingTests.audio_event
        lines = GeminiTtsStreamingTests.sse_lines(audio(b"\x01\x02"))
        lines += ["data: <html>proxy error</html>", ""]
        with self.assertRaises(gemini.GeminiTtsError) as raised:
            await self._run_stream(self._stream_client(lines))
        self.assertIn("invalid streaming event", str(raised.exception).lower())

    async def test_stream_upstream_429_preserves_rate_limit_status(self):
        client = self._stream_client([], status_code=429)
        with self.assertRaises(gemini.GeminiTtsError) as raised:
            await self._run_stream(client)
        self.assertEqual(raised.exception.status_code, 429)
        self.assertIn("rate-limited", str(raised.exception).lower())

    async def test_nonstream_upstream_429_preserves_rate_limit_status(self):
        response = FakeResponse(
            {"error": {"message": "Quota exceeded.", "code": 429}},
            status_code=429,
        )
        client = FakeHttpClient(response=response)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "server-only-test-key"}):
            with patch.object(gemini.httpx, "AsyncClient", return_value=client):
                with self.assertRaises(gemini.GeminiTtsError) as raised:
                    await gemini.generate_tts_audio("Synthetic sample.", "english")
        self.assertEqual(raised.exception.status_code, 429)
        self.assertIn("rate-limited", str(raised.exception).lower())


if __name__ == "__main__":
    unittest.main()
