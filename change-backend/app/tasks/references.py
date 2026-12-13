import hashlib
import re
import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.tasks.models import Task


_TASK_REFERENCE = re.compile(r"^tk_[0-9a-f]{64}$")

# PostgreSQL error codes where the digest fast path cannot run: the
# pgcrypto function is missing from the search path (42883) or the
# runtime role cannot execute it (42501). Only these fall back to the
# legacy scan; every other database error propagates to the caller.
_DIGEST_UNAVAILABLE_PGCODES = frozenset({"42883", "42501"})


def opaque_task_reference(user_id: uuid.UUID, task_id: uuid.UUID) -> str:
    digest = hashlib.sha256(f"{user_id}:{task_id}".encode()).hexdigest()
    return f"tk_{digest}"


async def _resolve_by_server_digest(
    db: AsyncSession, user_id: uuid.UUID, expected_hex: str
) -> uuid.UUID | None:
    """Match one task id without transferring the user's whole task list.

    PostgreSQL renders uuid values in the same canonical lowercase form
    as str(uuid), so the server-side digest compares exactly the bytes
    opaque_task_reference hashed. Returns None on no match.
    """
    statement = (
        select(Task.id)
        .where(
            Task.user_id == user_id,
            Task.is_deleted.is_(False),
            func.encode(
                func.digest(
                    func.convert_to(
                        func.concat(Task.user_id, ":", Task.id), "UTF8"
                    ),
                    "sha256",
                ),
                "hex",
            )
            == expected_hex,
        )
        .limit(1)
    )
    result = await db.execute(statement)
    return result.scalar_one_or_none()


async def _resolve_by_scan(
    db: AsyncSession, user_id: uuid.UUID, reference: str
) -> uuid.UUID | None:
    result = await db.execute(
        select(Task.id).where(
            Task.user_id == user_id,
            Task.is_deleted.is_(False),
        )
    )
    for task_id in result.scalars().all():
        if reference == opaque_task_reference(user_id, task_id):
            return task_id
    return None


async def resolve_task_reference(
    db: AsyncSession, user_id: uuid.UUID, reference: str
) -> uuid.UUID | None:
    if not _TASK_REFERENCE.fullmatch(reference):
        return None
    try:
        task_id = await _resolve_by_server_digest(db, user_id, reference[3:])
    except DBAPIError as error:
        pgcode = getattr(getattr(error, "orig", None), "pgcode", None)
        if pgcode not in _DIGEST_UNAVAILABLE_PGCODES:
            raise
        # The failed statement aborted the transaction; roll back so the
        # fallback scan runs clean. Nothing has been written yet.
        await db.rollback()
        return await _resolve_by_scan(db, user_id, reference)
    if task_id is not None:
        return task_id
    return await _resolve_by_scan(db, user_id, reference)
