import os
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import declarative_base

from app.db_context import RLSAwareSession

backend_dir = Path(__file__).resolve().parents[1]
load_dotenv(dotenv_path=backend_dir / ".env")

def get_database_url() -> str:
    """Runtime connection: always the least-privilege app role.

    Deliberately has no fallback to the migration-owner URL, so the
    application can never silently run as postgres.
    """
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL must be set in change-backend/.env before starting the app."
        )
    return url


def get_migration_url() -> str:
    """Migration-owner connection, for Alembic only.

    Prefers the explicit owner URL and falls back to DATABASE_URL for
    single-URL setups (local development without role separation).
    """
    url = os.getenv("SUPABASE_DB_URL") or os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "SUPABASE_DB_URL or DATABASE_URL must be set before running Alembic. "
            "Add it to change-backend/.env or your shell environment."
        )
    return url


DATABASE_URL = get_database_url()

# Per-command timeout, enforced client-side by asyncpg: the pooler
# overrides server-side statement_timeout, so this is the backstop that
# turns a hung statement into TimeoutError instead of a wedged worker.
# 30s: normal p95 is ~2s, and idempotency-lock waits behind a sibling
# generation are legitimate. Callers must rollback after a timeout
# before reusing the session (standard SQLAlchemy invalid-transaction
# semantics); the chat path already does.
ENGINE_CONNECT_ARGS = {"statement_cache_size": 0, "command_timeout": 30}

engine = create_async_engine(
    DATABASE_URL,
    pool_size=5,
    max_overflow=5,
    pool_timeout=10,
    pool_recycle=300,
    # Pre-ping off: it cost a full pooler round trip (measured 0.6-1.5s) on
    # every checkout. pool_recycle=300 already bounds connection age, so a
    # stale pooled connection is recycled within five minutes.
    pool_pre_ping=False,
    echo=False,
    connect_args=ENGINE_CONNECT_ARGS,
)

AsyncSessionLocal = async_sessionmaker(
    engine,
    expire_on_commit=False,
    class_=RLSAwareSession
)

Base = declarative_base()

async def get_db():
    async with AsyncSessionLocal() as session:
        yield session