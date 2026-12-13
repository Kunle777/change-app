"""Self-service account deletion.

Scope: deletes every user-owned row in the application database, including
tasks, task events, Brain Dumps, Check-ins, conversations, interactions,
pending actions, usage logs, wins, entitlements, and derived memory chunks
with their embeddings. Device tokens, consent flags, streaks, and profile
fields die with the users row.

Provider identity: after app data is gone (or found already gone), the
backend attempts Supabase Auth admin deletion when SUPABASE_URL and
SUPABASE_SERVICE_ROLE_KEY are configured, and reports the outcome in
provider_identity_removed. If that request fails, a minimal identity
tombstone prevents profile recreation while a later deletion retry removes
the Auth row.
Supabase sessions cannot be revoked server-side here. The client must
sign out locally after confirmed deletion; outstanding access tokens
stop working because the profile row is gone.
- There are no external files or stored objects to delete. Client-scheduled
  local notifications must be cancelled by the client.

The operation runs in a single transaction: any failure rolls back and
reports failure, so deletion is never silently partial. Repeating a
request is safe: a missing profile reports success with already_deleted.
"""

import logging
import hashlib
import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.users.models import DeletedUserIdentity, User
from app.users.supabase_admin import delete_auth_user
from sqlalchemy.dialects.postgresql import insert as pg_insert

logger = logging.getLogger(__name__)

# Children before parents. tasks, brain_dumps, and ai_usage_logs lack
# ON DELETE CASCADE, so explicit order matters; users is always last.
USER_OWNED_TABLES = (
    "memory_chunks",
    "memory_index_attempts",
    "pending_actions",
    "ai_interactions",
    "ai_conversations",
    "ai_usage_logs",
    "task_events",
    "task_event_outbox",
    "tasks",
    "task_series",
    "brain_dumps",
    "checkins",
    "wins",
    "feature_entitlements",
)


def _identity_lifecycle_lock_id(user_id: uuid.UUID) -> int:
    digest = hashlib.sha256(f"profile-lifecycle:{user_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


async def lock_identity_lifecycle(db: AsyncSession, user_id: uuid.UUID) -> None:
    await db.execute(
        text("SELECT pg_advisory_xact_lock(:lock_id)"),
        {"lock_id": _identity_lifecycle_lock_id(user_id)},
    )


async def identity_was_deleted(db: AsyncSession, user_id: uuid.UUID) -> bool:
    result = await db.execute(
        select(DeletedUserIdentity.user_id).where(
            DeletedUserIdentity.user_id == user_id
        )
    )
    return result.scalar_one_or_none() is not None


async def _write_deletion_tombstone(
    db: AsyncSession, user_id: uuid.UUID
) -> None:
    await db.execute(
        pg_insert(DeletedUserIdentity)
        .values(user_id=user_id)
        .on_conflict_do_nothing(index_elements=[DeletedUserIdentity.user_id])
    )


async def delete_user_account(db: AsyncSession, user_id: uuid.UUID) -> dict:
    """Delete all application data for user_id. Safe to retry."""
    await lock_identity_lifecycle(db, user_id)
    profile = (
        await db.execute(select(User.id).where(User.id == user_id))
    ).scalar_one_or_none()
    if profile is None:
        await _write_deletion_tombstone(db, user_id)
        await db.commit()
        provider_removed = await delete_auth_user(user_id) or False
        return {
            "status": "deleted",
            "already_deleted": True,
            "provider_identity_removed": provider_removed,
            "tables": {},
        }
    counts: dict[str, int] = {}
    try:
        await _write_deletion_tombstone(db, user_id)
        for table in USER_OWNED_TABLES:
            # Table names come from the module constant above, never from input.
            result = await db.execute(
                text(f"DELETE FROM {table} WHERE user_id = :user_id"),
                {"user_id": user_id},
            )
            counts[table] = result.rowcount or 0
        await db.execute(
            text("DELETE FROM users WHERE id = :user_id"), {"user_id": user_id}
        )
        await db.commit()
    except Exception:
        await db.rollback()
        logger.exception("Account deletion failed and was rolled back")
        raise
    logger.info("Account deletion completed")
    provider_removed = await delete_auth_user(user_id) or False
    return {
        "status": "deleted",
        "already_deleted": False,
        "provider_identity_removed": provider_removed,
        "tables": counts,
    }
