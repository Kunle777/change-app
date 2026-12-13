import os
import unittest

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/change_app_test",
)

from fastapi.security import HTTPAuthorizationCredentials  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from app.users.schemas import CountryUpdate  # noqa: E402


class CountryUpdateTests(unittest.TestCase):
    def test_accepts_iso_alpha2(self):
        self.assertEqual(CountryUpdate(country_code="NG").country_code, "NG")
        self.assertEqual(CountryUpdate(country_code="us").country_code, "us")

    def test_rejects_malformed_codes(self):
        for bad in ["", "N", "USA", "N1", "1N", "NG ", " N", "N-G", "12"]:
            with self.subTest(code=bad):
                with self.assertRaises(ValidationError):
                    CountryUpdate(country_code=bad)


class CorsConfigTests(unittest.TestCase):
    def test_no_wildcard_origin(self):
        import main

        origins = []
        for middleware in main.app.user_middleware:
            if middleware.cls.__name__ == "CORSMiddleware":
                origins.extend(middleware.kwargs.get("allow_origins", []))
        self.assertTrue(origins, "expected CORSMiddleware to be configured")
        self.assertNotIn("*", origins)
        self.assertIn("http://localhost:8081", origins)


class AuthErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_bad_token_returns_generic_401(self):
        from fastapi import HTTPException

        from app.users.dependencies import get_current_user

        credentials = HTTPAuthorizationCredentials(
            scheme="Bearer", credentials="not-a-real-token"
        )
        # Decode fails before any database use, so db is never touched.
        with self.assertRaises(HTTPException) as ctx:
            await get_current_user(credentials, None)
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(
            ctx.exception.detail, "Invalid authentication credentials"
        )


class HealthRouteTests(unittest.TestCase):
    def test_liveness_and_db_routes_registered(self):
        import main

        paths = {
            route.path
            for route in main.app.routes
            if hasattr(route, "path")
        }
        self.assertIn("/health", paths)
        self.assertIn("/health/db", paths)


class HealthDbGateTests(unittest.TestCase):
    @staticmethod
    def _client():
        from fastapi.testclient import TestClient

        import main

        return TestClient(main.app, raise_server_exceptions=False)

    def test_public_health_needs_no_auth(self):
        response = self._client().get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_db_health_rejects_unauthenticated(self):
        response = self._client().get("/health/db")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"detail": "Not authenticated"})

    def _authed_client(self, db):
        import main
        from app.database import get_db
        from app.users.dependencies import get_current_user

        main.app.dependency_overrides[get_current_user] = lambda: object()
        main.app.dependency_overrides[get_db] = lambda: db
        self.addCleanup(main.app.dependency_overrides.pop, get_current_user, None)
        self.addCleanup(main.app.dependency_overrides.pop, get_db, None)
        return self._client()

    def test_db_health_ok_when_db_available(self):
        from unittest.mock import AsyncMock

        db = AsyncMock()
        db.execute.return_value = None
        response = self._authed_client(db).get("/health/db")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"database": "ok"})
        db.execute.assert_awaited_once()

    def test_db_health_hides_details_when_db_down(self):
        from unittest.mock import AsyncMock

        from sqlalchemy.exc import SQLAlchemyError

        db = AsyncMock()
        db.execute.side_effect = SQLAlchemyError(
            "connection refused: host=db.internal port=5432"
        )
        response = self._authed_client(db).get("/health/db")
        self.assertEqual(response.status_code, 500)
        body = response.json()
        self.assertEqual(body["code"], "backend_error")
        serialized = response.text
        for leaked in ("db.internal", "5432", "connection refused", "SQLAlchemy"):
            self.assertNotIn(leaked, serialized)


class HealthReadyGateTests(unittest.TestCase):
    @staticmethod
    def _client():
        from fastapi.testclient import TestClient

        import main

        return TestClient(main.app, raise_server_exceptions=False)

    def test_ready_rejects_unauthenticated(self):
        response = self._client().get("/health/ready")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"detail": "Not authenticated"})

    def _authed_client(self, db):
        import main
        from app.database import get_db
        from app.users.dependencies import get_current_user

        main.app.dependency_overrides[get_current_user] = lambda: object()
        main.app.dependency_overrides[get_db] = lambda: db
        self.addCleanup(main.app.dependency_overrides.pop, get_current_user, None)
        self.addCleanup(main.app.dependency_overrides.pop, get_db, None)
        return self._client()

    def test_ready_ok_when_db_available(self):
        from unittest.mock import AsyncMock

        db = AsyncMock()
        db.execute.return_value = None
        response = self._authed_client(db).get("/health/ready")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ready"})

    def test_ready_hides_details_when_db_down(self):
        from unittest.mock import AsyncMock

        from sqlalchemy.exc import SQLAlchemyError

        db = AsyncMock()
        db.execute.side_effect = SQLAlchemyError(
            "connection refused: host=db.internal port=5432"
        )
        response = self._authed_client(db).get("/health/ready")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "not_ready"})
        for leaked in ("db.internal", "5432", "connection refused", "SQLAlchemy"):
            self.assertNotIn(leaked, response.text)


class DocsVisibilityTests(unittest.TestCase):
    def test_dev_docs_available(self):
        import main

        paths = {
            route.path for route in main.app.routes if hasattr(route, "path")
        }
        self.assertIn("/docs", paths)
        self.assertIn("/openapi.json", paths)

    def test_hosted_env_disables_docs_kwargs(self):
        from unittest.mock import patch

        import main

        for env in ("production", "staging", "hosted", "PRODUCTION "):
            with self.subTest(env=env), patch.dict(os.environ, {"APP_ENV": env}):
                self.assertEqual(
                    main._docs_kwargs(),
                    {"docs_url": None, "redoc_url": None, "openapi_url": None},
                )
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("APP_ENV", None)
            self.assertEqual(main._docs_kwargs(), {})

    def test_hosted_app_has_no_docs_routes(self):
        import importlib
        from unittest.mock import patch

        with patch.dict(os.environ, {"APP_ENV": "production"}):
            import main

            reloaded = importlib.reload(main)
        try:
            paths = {
                route.path
                for route in reloaded.app.routes
                if hasattr(route, "path")
            }
            self.assertNotIn("/docs", paths)
            self.assertNotIn("/redoc", paths)
            self.assertNotIn("/openapi.json", paths)
            self.assertIn("/health", paths)
        finally:
            importlib.reload(main)


class InputCapTests(unittest.TestCase):
    def test_oversized_chat_message_rejected(self):
        from app.ai.schemas import ChatRequest

        with self.assertRaises(ValidationError):
            ChatRequest(message="x" * 4001)
        self.assertEqual(len(ChatRequest(message="x" * 4000).message), 4000)
        self.assertTrue(ChatRequest(message="hello").message)

    def test_oversized_braindump_rejected(self):
        from app.braindump.schemas import BrainDumpCreate

        with self.assertRaises(ValidationError):
            BrainDumpCreate(content="x" * 1001)
        self.assertEqual(len(BrainDumpCreate(content="x" * 1000).content), 1000)

    def test_oversized_chat_returns_422_without_quota_use(self):
        from unittest.mock import AsyncMock

        from fastapi.testclient import TestClient

        import main
        from app.database import get_db
        from app.users.dependencies import get_current_user

        db = AsyncMock()
        main.app.dependency_overrides[get_current_user] = lambda: object()
        main.app.dependency_overrides[get_db] = lambda: db
        self.addCleanup(main.app.dependency_overrides.pop, get_current_user, None)
        self.addCleanup(main.app.dependency_overrides.pop, get_db, None)

        response = TestClient(main.app, raise_server_exceptions=False).post(
            "/api/ai/chat", json={"message": "x" * 4001}
        )

        self.assertEqual(response.status_code, 422)
        executed = " ".join(
            str(call.args[0]) for call in db.execute.call_args_list
        )
        self.assertNotIn("ai_usage_logs", executed)


if __name__ == "__main__":
    unittest.main()
