from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.database import DATABASE_URL, ENGINE_CONNECT_ARGS
from app.db_context import RLSAwareSession, maintenance_job


@asynccontextmanager
async def celery_db_session() -> AsyncIterator[AsyncSession]:
    """
    Async session for out-of-request background work (historic name).

    Creates a fresh engine and connection per invocation using NullPool so that
    asyncpg connections are never reused across the separate event loops that
    asyncio.run() creates and closes for each execution.

    The existing FastAPI engine (app/database.py) is not affected.
    """
    engine = create_async_engine(
        DATABASE_URL,
        poolclass=NullPool,
        connect_args=ENGINE_CONNECT_ARGS,
    )
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=RLSAwareSession)
    try:
        async with factory() as session:
            yield session
    finally:
        await engine.dispose()


@asynccontextmanager
async def maintenance_db_session(job_name: str) -> AsyncIterator[AsyncSession]:
    """Fresh session declaring a named cross-user maintenance job."""
    async with celery_db_session() as db:
        async with maintenance_job(db, job_name):
            yield db
