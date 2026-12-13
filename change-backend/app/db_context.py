"""Transaction-local Row-Level Security context.

Postgres cannot see the end user directly: the backend connects with a
single application role and never forwards the Supabase JWT, so
auth.uid() is unusable. Instead, user-scoped sessions declare their
identity with SET LOCAL app.current_user_id, and the small set of
cross-user maintenance jobs declares SET LOCAL app.maintenance_job.

Both settings are transaction-local (the `true` third argument to
set_config): they die at COMMIT/ROLLBACK and can never leak across
pooled checkouts. Because several flows keep working in one session
after a commit (sweeps, usage logging after a chat commit),
RLSAwareSession re-asserts the context from a ContextVar, which itself
is scoped to the current request or job. The re-stamp is lazy: commit
and rollback only mark the session, and the next statement re-applies
the stamp first, so a commit that ends the request costs no extra
round trip.
"""

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.request_metrics import note_query

logger = logging.getLogger(__name__)

USER_CONTEXT_KEY = "app.current_user_id"
MAINTENANCE_CONTEXT_KEY = "app.maintenance_job"

# The only cross-user jobs the RLS policies recognise. These names must
# match the Celery task names and the maintenance policy allowlist.
MAINTENANCE_JOBS = frozenset(
    {
        "app.tasks_celery.check_reminders",
        "app.tasks_celery.spawn_recurring_task_job",
        "app.tasks_celery.record_overdue_task_events_job",
        "app.tasks_celery.deliver_task_event_outbox_job",
        "app.memory.tasks.sweep_memory_index_job",
    }
)

_request_user_id: ContextVar[uuid.UUID | None] = ContextVar(
    "elvyn_request_user_id", default=None
)
_maintenance_job: ContextVar[str | None] = ContextVar(
    "elvyn_maintenance_job", default=None
)


async def set_request_user(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Declare the acting user for this transaction and following ones."""
    if not isinstance(user_id, uuid.UUID):
        raise TypeError("user_id must be a UUID")
    _request_user_id.set(user_id)
    _maintenance_job.set(None)
    await db.execute(
        text("SELECT set_config('app.current_user_id', :user_id, true)"),
        {"user_id": str(user_id)},
    )


async def reapply_context(db: AsyncSession) -> None:
    """Re-assert context after commit/rollback ended the transaction."""
    user_id = _request_user_id.get()
    if user_id is not None:
        await db.execute(
            text("SELECT set_config('app.current_user_id', :user_id, true)"),
            {"user_id": str(user_id)},
        )
        return
    job = _maintenance_job.get()
    if job is not None:
        await db.execute(
            text("SELECT set_config('app.maintenance_job', :job, true)"),
            {"job": job},
        )


@asynccontextmanager
async def maintenance_job(
    db: AsyncSession, job_name: str
) -> AsyncIterator[AsyncSession]:
    """Declare a named cross-user maintenance job. Allowlisted only."""
    if job_name not in MAINTENANCE_JOBS:
        raise ValueError(f"Unknown maintenance job: {job_name}")
    user_token = _request_user_id.set(None)
    job_token = _maintenance_job.set(job_name)
    await db.execute(
        text("SELECT set_config('app.maintenance_job', :job, true)"),
        {"job": job_name},
    )
    logger.info("maintenance database context enabled job=%s", job_name)
    try:
        yield db
    finally:
        _request_user_id.reset(user_token)
        _maintenance_job.reset(job_token)


def clear_db_context() -> None:
    """Forget ambient context. Mainly for tests."""
    _request_user_id.set(None)
    _maintenance_job.set(None)


class RLSAwareSession(AsyncSession):
    """AsyncSession that keeps RLS context alive across commits.

    The stamp is re-applied lazily: commit()/rollback() only mark the
    session, and the next statement entry point re-asserts the context
    before running. Every statement still executes stamped; a commit
    that ends the request simply pays no extra round trip. Invariant:
    any new statement path added to this class must call
    _restamp_if_needed() first, the same as the overrides below.
    """

    _rls_restamp = False

    async def _restamp_if_needed(self) -> None:
        if self._rls_restamp:
            self._rls_restamp = False
            await reapply_context(self)

    async def execute(self, *args, **kwargs):
        await self._restamp_if_needed()
        note_query()
        return await super().execute(*args, **kwargs)

    async def refresh(self, *args, **kwargs):
        await self._restamp_if_needed()
        note_query()
        return await super().refresh(*args, **kwargs)

    async def scalar(self, *args, **kwargs):
        await self._restamp_if_needed()
        note_query()
        return await super().scalar(*args, **kwargs)

    async def scalars(self, *args, **kwargs):
        await self._restamp_if_needed()
        note_query()
        return await super().scalars(*args, **kwargs)

    async def flush(self, *args, **kwargs):
        await self._restamp_if_needed()
        return await super().flush(*args, **kwargs)

    async def get(self, *args, **kwargs):
        # Deliberately uncounted: identity-map hits issue no SQL, so a flat
        # increment would over-report. Services rarely use get() on hot paths.
        await self._restamp_if_needed()
        return await super().get(*args, **kwargs)

    async def commit(self) -> None:
        await super().commit()
        self._rls_restamp = True

    async def rollback(self) -> None:
        await super().rollback()
        self._rls_restamp = True
