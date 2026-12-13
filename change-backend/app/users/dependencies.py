import logging
import uuid

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.database import get_db
from app.db_context import set_request_user
from app.users.entitlements_models import FeatureEntitlements
from app.users.security import decode_supabase_token
from app.users.models import User
from app.users.deletion import identity_was_deleted

logger = logging.getLogger(__name__)

security = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> User:
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = credentials.credentials

    try:
        payload = decode_supabase_token(token)
        user_id = uuid.UUID(str(payload.get("sub")))
    except Exception as exc:
        logger.warning("JWT verification failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    # Declare RLS identity before touching user tables: under row-level
    # security the profile row itself is only visible to its owner.
    await set_request_user(db, user_id)
    # The entitlement rides along so policy checks below never re-query it:
    # one round trip here replaces a second users+entitlements lookup on
    # every consent-gated route.
    result = await db.execute(
        select(User, FeatureEntitlements.ai_enabled)
        .outerjoin(
            FeatureEntitlements, FeatureEntitlements.user_id == User.id
        )
        .where(User.id == user_id)
    )
    row = result.first()
    if row is None:
        # The profile is missing: distinguish a deleted account (410) from
        # one that was never provisioned (404). The tombstone check runs
        # only on this path because the deletion transaction writes the
        # tombstone and removes the profile atomically, so a present
        # profile proves no tombstone exists. Common case: 2 round trips
        # here instead of 3.
        if await identity_was_deleted(db, user_id):
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="This account has been deleted",
            )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User profile not found",
        )
    user, ai_enabled = row
    user.email_from_token = payload.get("email")
    user.feature_ai_enabled = ai_enabled
    return user
