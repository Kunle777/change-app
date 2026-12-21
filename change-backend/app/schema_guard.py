"""Startup schema-compatibility guard.

Every task and pending-action query selects the full ORM row, so a backend
deploy whose migration has not run yet fails all of those paths with
"column does not exist" 500s (task creation, task lists, and chat action
staging at once). This guard probes the columns the current code requires
and fails startup loudly — naming the missing migration — instead of
serving those 500s.

Connection problems are NOT fatal here: the readiness probe already covers
a down database. Only proven schema drift stops boot.
"""

import logging

from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

logger = logging.getLogger(__name__)

# (table, column, migration revision that adds it). Extend this table when a
# deploy adds a column the ORM requires on every read.
REQUIRED_COLUMNS = (
    ("tasks", "client_request_key", "a7e4c1d9f306"),
    ("pending_actions", "action_fingerprint", "a7e4c1d9f306"),
)


def _is_missing_column(error: Exception) -> bool:
    message = str(error).lower()
    return "column" in message and "does not exist" in message


async def verify_schema_compatible(engine) -> None:
    """Raise RuntimeError naming the missing migration when required columns
    are absent. Warn and return when the database itself is unreachable."""
    missing: list[tuple[str, str, str]] = []
    for table, column, revision in REQUIRED_COLUMNS:
        try:
            async with engine.connect() as connection:
                await connection.execute(
                    text(f"SELECT {column} FROM {table} WHERE false LIMIT 0")
                )
        except ProgrammingError as error:
            if _is_missing_column(error):
                missing.append((table, column, revision))
            else:
                raise
        except Exception as error:
            logger.warning(
                "Schema guard skipped: database unreachable (%s)",
                type(error).__name__,
            )
            return
    if missing:
        details = ", ".join(
            f"{table}.{column} (migration {revision})"
            for table, column, revision in missing
        )
        message = (
            f"Database schema is behind the code: missing {details}. "
            "Run `alembic upgrade head` from change-backend (SUPABASE_DB_URL) "
            "before starting this build."
        )
        logger.critical(message)
        raise RuntimeError(message)
