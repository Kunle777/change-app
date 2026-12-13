import os
from pathlib import Path

from dotenv import load_dotenv


BACKEND_DIR = Path(__file__).resolve().parents[1]


def load_database_environment() -> None:
    load_dotenv(dotenv_path=BACKEND_DIR / ".env")


load_database_environment()


def get_database_url() -> str:
    """Return the least-privilege application connection URL."""
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL must be set in change-backend/.env before starting the app."
        )
    return url


def get_migration_url() -> str:
    """Return the explicit database-owner URL used by Alembic."""
    url = os.getenv("SUPABASE_DB_URL")
    if not url:
        raise RuntimeError(
            "SUPABASE_DB_URL must be set to the migration-owner connection before "
            "running Alembic. The runtime DATABASE_URL is intentionally not used."
        )
    return url


def alembic_url_for_config(raw_url: str) -> str:
    """Normalize PostgreSQL driver names and escape ConfigParser percent signs."""
    if "+asyncpg" in raw_url:
        url = raw_url.replace("+asyncpg", "")
    elif "+psycopg" in raw_url:
        url = raw_url.replace("+psycopg", "+psycopg2")
    else:
        url = raw_url
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    return url.replace("%", "%%")
