import os

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker

from app.db_context import RLSAwareSession
from app.db_base import Base
from app.db_config import get_database_url, get_migration_url
from app.request_metrics import InstrumentedAsyncAdaptedQueuePool, instrument_engine


DATABASE_URL = get_database_url()

# Per-command timeout, enforced client-side by asyncpg: the pooler
# overrides server-side statement_timeout, so this is the backstop that
# turns a hung statement into TimeoutError instead of a wedged worker.
# 30s: normal p95 is ~2s, and idempotency-lock waits behind a sibling
# generation are legitimate. Callers must rollback after a timeout
# before reusing the session (standard SQLAlchemy invalid-transaction
# semantics); the chat path already does.
ENGINE_CONNECT_ARGS = {"statement_cache_size": 0, "command_timeout": 30}

def _pool_setting(name: str, default: int, minimum: int = 0) -> int:
    raw_value = os.getenv(name)
    try:
        value = default if raw_value is None else int(raw_value)
    except ValueError as error:
        raise RuntimeError(f"{name} must be an integer") from error
    if value < minimum:
        raise RuntimeError(f"{name} must be at least {minimum}")
    return value


DB_POOL_SIZE = _pool_setting("DB_POOL_SIZE", 3, minimum=1)
DB_MAX_OVERFLOW = _pool_setting("DB_MAX_OVERFLOW", 1)
DB_POOL_TIMEOUT = _pool_setting("DB_POOL_TIMEOUT", 10, minimum=1)
DB_POOL_RECYCLE = _pool_setting("DB_POOL_RECYCLE", 300, minimum=1)

engine = create_async_engine(
    DATABASE_URL,
    poolclass=InstrumentedAsyncAdaptedQueuePool,
    pool_size=DB_POOL_SIZE,
    max_overflow=DB_MAX_OVERFLOW,
    pool_timeout=DB_POOL_TIMEOUT,
    pool_recycle=DB_POOL_RECYCLE,
    # Pre-ping off: it cost a full pooler round trip (measured 0.6-1.5s) on
    # every checkout. pool_recycle=300 already bounds connection age, so a
    # stale pooled connection is recycled within five minutes.
    pool_pre_ping=False,
    echo=False,
    connect_args=ENGINE_CONNECT_ARGS,
)
instrument_engine(engine)

AsyncSessionLocal = async_sessionmaker(
    engine,
    expire_on_commit=False,
    class_=RLSAwareSession
)

async def get_db():
    async with AsyncSessionLocal() as session:
        yield session