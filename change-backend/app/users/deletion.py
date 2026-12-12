"""Self-service account deletion.

Scope: deletes every user-owned row in the application database, including
tasks, task events, Brain Dumps, Check-ins, conversations, interactions,
pending actions, usage logs, wins, entitlements, and derived memory chunks
with their embeddings. Device tokens, consent flags, streaks, and profile
fields die with the users row.

Provider identity: after app data is gone (or found already gone), the
backend attempts Supabase Auth admin deletion when SUPABASE_URL and
SUPABASE_SERVICE_ROLE_KEY are configured, and reports the outcome in
provider_identity_removed. Without the key the Auth row survives until
an operator removes it, but the account is unusable anyway because
every authenticated request fails profile lookup.
Supabase sessions cannot be revoked server-side here. The client must
sign out locally after confirmed deletion; outstanding access tokens
stop working because the profile row is gone.
- There are no external files or stored objects to delete: the backend
  keeps no uploads, avatars, buckets, or audit tables, and FCM delivery
  is stateless (the token dies with the users row). Client-scheduled
  notifications must be cancelled by the client.

The operation runs in a single transaction: any failure rolls back and
reports failure, so deletion is never silently partial. Repeating a
request is safe: a missing profile reports success with already_deleted.
"""

import logging
import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.users.models import User
from app.users.supabase_admin import delete_auth_user

logger = logging.getLogger(__name__)

# Children before parents. tasks, brain_dumps, and ai_usage_logs lack
# ON DELETE CASCADE, so explicit order matters; users is always last.
USER_OWNED_TABLES = (
    "memory_chunks",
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


async def delete_user_account(db: AsyncSession, user_id: uuid.UUID) -> dict:
    """Delete all application data for user_id. Safe to retry."""
    profile = (
        await db.execute(select(User.id).where(User.id == user_id))
    ).scalar_one_or_none()
    if profile is None:
        provider_removed = await delete_auth_user(user_id) or False
        return {
            "status": "deleted",
            "already_deleted": True,
            "provider_identity_removed": provider_removed,
            "tables": {},
        }
    counts: dict[str, int] = {}
    try:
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
