"""Standalone RAG memory-indexing sweep runner (no Celery, no Redis).

LEGACY: superseded by app.maintenance_runner (hourly unified cron). Do not
deploy as a second schedule; kept only until the unified cutover verifies.

Cron entry point that reuses the existing sweep implementation and the
existing maintenance database session:

    python -m app.memory.sweep_runner        # from change-backend

Environment:
    DATABASE_URL    required, same Supabase pooler URL the API uses
                    (restricted role; never migration credentials).
    GEMINI_API_KEY  required for embedding new or changed chunks.
    SWEEP_LIMIT     optional batch size per source kind, 1-1000 (default 50).

Concurrency: a fixed PostgreSQL session-level advisory lock serializes
runners. A second concurrent runner exits 0 with status
``skipped_locked`` instead of duplicating embedding work. The lock is
session-scoped (NOT xact-scoped) because the sweep commits internally;
it is always released in ``finally``.

Ownership note: while the ``sweep-memory-index`` Beat entry still exists,
Beat and cron may briefly overlap. Overlap is wasteful but safe
(content-hash guard + unique upsert). Remove the Beat entry only after
the Railway Cron service is verified operational.
"""

import asyncio
import hashlib
import json
import logging
import os
import sys
import time

from sqlalchemy import text

from app.celery_database import maintenance_db_session
from app.memory.indexer import sweep_memory_index

logger = logging.getLogger(__name__)

JOB_NAME = "app.memory.tasks.sweep_memory_index_job"
LOCK_ID = int.from_bytes(
    hashlib.sha256(b"elvyn:memory-sweep-runner").digest()[:8], "big", signed=True
)
DEFAULT_LIMIT = 50
MAX_LIMIT = 1000

EXIT_OK = 0
EXIT_RUNTIME_ERROR = 1
EXIT_CONFIG_ERROR = 2


class SweepRunnerConfigError(ValueError):
    """Invalid runner configuration (environment or arguments)."""


def parse_limit(raw: str | None) -> int:
    """Validate SWEEP_LIMIT: a positive int within a sane bound."""
    if raw is None or not raw.strip():
        return DEFAULT_LIMIT
    try:
        limit = int(raw)
    except (TypeError, ValueError):
        raise SweepRunnerConfigError(
            f"SWEEP_LIMIT must be an integer between 1 and {MAX_LIMIT}"
        ) from None
    if not 1 <= limit <= MAX_LIMIT:
        raise SweepRunnerConfigError(
            f"SWEEP_LIMIT must be an integer between 1 and {MAX_LIMIT}"
        )
    return limit


async def run_sweep_once(*, limit: int = DEFAULT_LIMIT) -> dict:
    """Run one bounded sweep batch; see module docstring for semantics."""
    if not os.getenv("GEMINI_API_KEY"):
        raise SweepRunnerConfigError("GEMINI_API_KEY is required for embedding")
    started = time.monotonic()
    async with maintenance_db_session(JOB_NAME) as db:
        locked = await db.scalar(
            text("SELECT pg_try_advisory_lock(:lock_id)"), {"lock_id": LOCK_ID}
        )
        if not locked:
            return {
                "status": "skipped_locked",
                "reason": "another runner holds the sweep lock",
                "duration_seconds": round(time.monotonic() - started, 3),
            }
        try:
            stats = await sweep_memory_index(db, limit=limit)
        finally:
            await db.execute(
                text("SELECT pg_advisory_unlock(:lock_id)"), {"lock_id": LOCK_ID}
            )
    return {
        "status": "ok",
        "indexed": stats.get("indexed", 0),
        "failed": stats.get("failed", 0),
        "reembedded": stats.get("reembedded", 0),
        "duration_seconds": round(time.monotonic() - started, 3),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry: parse env, run once, print one JSON result line."""
    del argv  # configuration comes from the environment only
    started = time.monotonic()
    try:
        limit = parse_limit(os.getenv("SWEEP_LIMIT"))
        result = asyncio.run(run_sweep_once(limit=limit))
    except SweepRunnerConfigError as error:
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
        logger.exception("Memory sweep runner failed")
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
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
