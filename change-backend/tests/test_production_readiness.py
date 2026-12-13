import os
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError


class SharedRateLimitStorageTests(unittest.TestCase):
    def test_explicit_shared_storage_takes_precedence_over_celery_redis(self):
        from app.users.security import rate_limit_storage_uri

        with patch.dict(
            os.environ,
            {
                "RATE_LIMIT_STORAGE_URI": "redis://shared:6379/4",
                "REDIS_URL": "redis://broker:6379/0",
            },
            clear=True,
        ):
            self.assertEqual(
                rate_limit_storage_uri(), "redis://shared:6379/4"
            )

    def test_celery_redis_is_fallback_shared_storage(self):
        from app.users.security import rate_limit_storage_uri

        with patch.dict(
            os.environ, {"REDIS_URL": "rediss://broker.example/0"}, clear=True
        ):
            self.assertEqual(
                rate_limit_storage_uri(), "rediss://broker.example/0"
            )


class ReadinessProbeTests(unittest.TestCase):
    @staticmethod
    def _client(db):
        import main
        from app.database import get_db
        from app.users.dependencies import get_current_user

        main.app.dependency_overrides[get_current_user] = lambda: object()
        main.app.dependency_overrides[get_db] = lambda: db
        return TestClient(main.app, raise_server_exceptions=False)

    def tearDown(self):
        import main
        from app.database import get_db
        from app.users.dependencies import get_current_user

        main.app.dependency_overrides.pop(get_current_user, None)
        main.app.dependency_overrides.pop(get_db, None)

    def test_ready_rejects_unauthenticated(self):
        import main
        from app.users.dependencies import get_current_user

        main.app.dependency_overrides.pop(get_current_user, None)
        response = TestClient(
            main.app, raise_server_exceptions=False
        ).get("/health/ready")

        self.assertEqual(response.status_code, 401)

    def test_ready_when_database_query_succeeds(self):
        db = AsyncMock()
        response = self._client(db).get("/health/ready")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ready"})
        db.execute.assert_awaited_once()

    def test_not_ready_when_database_query_fails(self):
        db = AsyncMock()
        db.execute.side_effect = SQLAlchemyError(
            "connection refused: private-db.example"
        )
        response = self._client(db).get("/health/ready")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "not_ready"})
        self.assertNotIn("private-db.example", response.text)


if __name__ == "__main__":
    unittest.main()
