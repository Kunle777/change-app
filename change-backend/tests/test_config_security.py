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


if __name__ == "__main__":
    unittest.main()
