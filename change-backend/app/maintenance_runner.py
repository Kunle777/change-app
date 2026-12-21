"""Unified PostgreSQL maintenance runner (no Celery, no Redis).

Cron entry point that executes the four useful scheduled background
operations through the existing business logic and the existing
maintenance database sessions:

    python -m app.maintenance_runner        # from change-backend

Environment:
    DATABASE_URL    required, same Supabase pooler URL the API uses
                    (restricted role; never migration credentials).
    GEMINI_API_KEY  required for the memory indexing sweep.
    SWEEP_LIMIT     optional memory batch size per source kind, 1-1000
                    (default 50, same as the standalone sweep runner).
    OUTBOX_LIMIT    optional outbox batch size, 1-1000 (default 100,
                    the existing delivery default).

Operations, each in its own session with independent commit handling:
    1. memory_sweep  - sweep_memory_index (RAG indexing + reconciliation)
    2. recurring     - run_recurring_maintenance (series + legacy paths)
    3. overdue       - record_overdue_task_events (audit events only)
    4. outbox        - deliver_task_event_outbox (outbox -> append-only log)

A failure in one operation never rolls back another: each runs in a
separate session, the runner continues with the rest, and a non-zero
exit code reports that something failed.

Concurrency: a fixed PostgreSQL session-level advisory lock serializes
runners. A second concurrent runner exits 0 with status
``skipped_locked``. The lock is session-scoped (NOT xact-scoped)
because the operations commit internally; it is always released in
``finally``. The lock id differs from the standalone sweep runner's so
the two can overlap during the transition (overlap is wasteful but
safe: content-hash guards, unique upserts and SKIP LOCKED).

Ownership note: this runner owns all four schedules. The Celery Beat
entries were removed with the cutover; the Worker/Beat services remain
until the operator stops them.
"""

import asyncio
import hashlib
import json
import logging
import os
import sys
import time

from sqlalchemy import text

from app.celery_database import celery_db_session, maintenance_db_session
from app.memory.indexer import sweep_memory_index
from app.tasks.recurrence_service import run_recurring_maintenance
from app.tasks.service import record_overdue_task_events as record_overdue_events
from app.tasks.task_event_service import deliver_task_event_outbox

logger = logging.getLogger(__name__)

MEMORY_JOB = "app.memory.tasks.sweep_memory_index_job"
RECURRING_JOB = "app.tasks_celery.spawn_recurring_task_job"
OVERDUE_JOB = "app.tasks_celery.record_overdue_task_events_job"
OUTBOX_JOB = "app.tasks_celery.deliver_task_event_outbox_job"

LOCK_ID = int.from_bytes(
    hashlib.sha256(b"elvyn:unified-maintenance-runner").digest()[:8],
    "big",
    signed=True,
)
DEFAULT_SWEEP_LIMIT = 50
MAX_SWEEP_LIMIT = 1000
DEFAULT_OUTBOX_LIMIT = 100
MAX_OUTBOX_LIMIT = 1000
RECURRING_HORIZON_DAYS = 30

EXIT_OK = 0
EXIT_RUNTIME_ERROR = 1
EXIT_CONFIG_ERROR = 2


class MaintenanceRunnerConfigError(ValueError):
    """Invalid runner configuration (environment or arguments)."""


def parse_limit(raw: str | None, *, name: str, default: int, maximum: int) -> int:
    """Validate a batch-limit variable: a positive int within a sane bound."""
    if raw is None or not raw.strip():
        return default
    try:
        limit = int(raw)
    except (TypeError, ValueError):
        raise MaintenanceRunnerConfigError(
            f"{name} must be an integer between 1 and {maximum}"
        ) from None
    if not 1 <= limit <= maximum:
        raise MaintenanceRunnerConfigError(
            f"{name} must be an integer between 1 and {maximum}"
        )
    return limit


async def _run_memory_sweep(*, sweep_limit: int) -> dict:
    async with maintenance_db_session(MEMORY_JOB) as db:
        stats = await sweep_memory_index(db, limit=sweep_limit)
    return {
        "indexed": stats.get("indexed", 0),
        "failed": stats.get("failed", 0),
        "reembedded": stats.get("reembedded", 0),
        "unpermitted_deleted": stats.get("unpermitted_deleted", 0),
        "orphans_deleted": stats.get("orphans_deleted", 0),
    }


async def _run_recurring() -> dict:
    async with maintenance_db_session(RECURRING_JOB) as db:
        return await run_recurring_maintenance(
            db, horizon_days=RECURRING_HORIZON_DAYS
        )


async def _run_overdue() -> dict:
    async with maintenance_db_session(OVERDUE_JOB) as db:
        logged = await record_overdue_events(db)
    return {"logged": logged}


async def _run_outbox(*, outbox_limit: int) -> dict:
    async with maintenance_db_session(OUTBOX_JOB) as db:
        delivered = await deliver_task_event_outbox(db, limit=outbox_limit)
    return {"delivered": delivered}


async def run_maintenance(
    *,
    sweep_limit: int = DEFAULT_SWEEP_LIMIT,
    outbox_limit: int = DEFAULT_OUTBOX_LIMIT,
) -> dict:
    """Run all four operations once; see module docstring for semantics."""
    if not os.getenv("GEMINI_API_KEY"):
        raise MaintenanceRunnerConfigError("GEMINI_API_KEY is required for embedding")
    started = time.monotonic()
    operations: dict[str, dict] = {}
    # Dedicated lock connection, held for the whole run: it survives the
    # operations' internal commits because they use separate sessions.
    async with celery_db_session() as lock_db:
        locked = await lock_db.scalar(
            text("SELECT pg_try_advisory_lock(:lock_id)"), {"lock_id": LOCK_ID}
        )
        if not locked:
            return {
                "status": "skipped_locked",
                "reason": "another runner holds the maintenance lock",
                "duration_seconds": round(time.monotonic() - started, 3),
            }
        try:
            plan = (
                ("memory_sweep", _run_memory_sweep(sweep_limit=sweep_limit)),
                ("recurring", _run_recurring()),
                ("overdue", _run_overdue()),
                ("outbox", _run_outbox(outbox_limit=outbox_limit)),
            )
            for name, operation in plan:
                op_started = time.monotonic()
                try:
                    stats = await operation
                except Exception as error:  # noqa: BLE001 - one op must not stop the rest
                    logger.exception("Maintenance operation %s failed", name)
                    operations[name] = {
                        "status": "failed",
                        "error": f"{type(error).__name__}: {error}",
                        "duration_seconds": round(time.monotonic() - op_started, 3),
                    }
                else:
                    operations[name] = {
                        "status": "ok",
                        **stats,
                        "duration_seconds": round(time.monotonic() - op_started, 3),
                    }
        finally:
            try:
                await lock_db.execute(
                    text("SELECT pg_advisory_unlock(:lock_id)"), {"lock_id": LOCK_ID}
                )
            except Exception:  # noqa: BLE001 - PG releases the lock on disconnect; a dead lock connection must not fail committed work
                logger.warning(
                    "Maintenance lock release failed; "
                    "the lock is freed when its connection closes",
                    exc_info=True,
                )
    failed = [name for name, result in operations.items() if result["status"] != "ok"]
    return {
        "status": "ok" if not failed else "partial",
        "failed_operations": failed,
        "operations": operations,
        "duration_seconds": round(time.monotonic() - started, 3),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry: parse env, run once, print one JSON result line."""
    del argv  # configuration comes from the environment only
    started = time.monotonic()
    try:
        sweep_limit = parse_limit(
            os.getenv("SWEEP_LIMIT"),
            name="SWEEP_LIMIT",
            default=DEFAULT_SWEEP_LIMIT,
            maximum=MAX_SWEEP_LIMIT,
        )
        outbox_limit = parse_limit(
            os.getenv("OUTBOX_LIMIT"),
            name="OUTBOX_LIMIT",
            default=DEFAULT_OUTBOX_LIMIT,
            maximum=MAX_OUTBOX_LIMIT,
        )
        result = asyncio.run(
            run_maintenance(sweep_limit=sweep_limit, outbox_limit=outbox_limit)
        )
    except MaintenanceRunnerConfigError as error:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": str(error),
                    "duration_seconds": round(time.monotonic() - started, 3),
                }
            )
        )
        return EXIT_CONFIG_ERROR
    except Exception as error:  # noqa: BLE001 - cron entry reports and exits nonzero
        logger.exception("Maintenance runner failed")
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": f"{type(error).__name__}: {error}",
                    "duration_seconds": round(time.monotonic() - started, 3),
                }
            )
        )
        return EXIT_RUNTIME_ERROR
    print(json.dumps(result))
    if result.get("status") == "partial":
        return EXIT_RUNTIME_ERROR
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
