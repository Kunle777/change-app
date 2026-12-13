import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.database import get_db
from app.db_context import set_request_user
from app.users.deletion import (
    delete_user_account,
    identity_was_deleted,
    lock_identity_lifecycle,
)
from app.users.models import User
from app.users.dependencies import get_current_user
from app.users.security import decode_supabase_token
from app.users.service import (
    update_fcm_token,
    get_or_create_entitlements,
    set_country_code,
    record_daily_activity,
    get_activity_streak,
)
from app.users.schemas import EntitlementsResponse, CountryUpdate, UserProfileResponse

router = APIRouter(prefix="/api", tags=["auth"])

bearer = HTTPBearer(auto_error=False)


class FcmTokenUpdate(BaseModel):
    token: str


class ToggleCheckinsRequest(BaseModel):
    enabled: bool


class ToggleCalendarSyncRequest(BaseModel):
    enabled: bool


class ActivityRequest(BaseModel):
    timezone: str = "Africa/Lagos"


# All register/login/refresh/forgot-password/reset-password routes have been
# retired — Supabase Auth handles these client-side via the SDK.

# Hidden token route kept as a no-op so OAuth2PasswordBearer tokenUrl resolves
# without 404 in Swagger UI.
@router.post("/auth/token", include_in_schema=False)
async def swagger_token_placeholder():
    return {"detail": "Use Supabase Auth SDK to obtain tokens."}


@router.get("/auth/profile")
async def get_profile(current_user: User = Depends(get_current_user)):
    return {
        "id": str(current_user.id),
        "country_code": current_user.country_code,
    }


@router.patch("/auth/fcm-token")
async def patch_fcm_token(
    data: FcmTokenUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    updated_user = await update_fcm_token(db, current_user, data.token)
    return {"id": str(updated_user.id), "fcm_token": updated_user.fcm_token}


@router.post("/users/activity")
async def record_user_activity(
    payload: ActivityRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return await record_daily_activity(db, current_user.id, payload.timezone)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))


@router.get("/users/activity")
async def get_user_activity(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await get_activity_streak(db, current_user.id)


@router.patch("/auth/me/checkins-toggle")
async def toggle_checkins(
    payload: ToggleCheckinsRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    current_user.checkins_enabled = payload.enabled
    await db.commit()
    return {"checkins_enabled": current_user.checkins_enabled}


@router.patch("/auth/me/calendar-sync")
async def toggle_calendar_sync(
    payload: ToggleCalendarSyncRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    current_user.calendar_sync_enabled = payload.enabled
    await db.commit()
    return {"calendar_sync_enabled": current_user.calendar_sync_enabled}


@router.patch("/users/country", response_model=EntitlementsResponse)
async def update_country(
    payload: CountryUpdate,
    current_user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await set_country_code(db, current_user.id, payload.country_code)


@router.get("/users/entitlements", response_model=EntitlementsResponse)
async def get_entitlements(
    current_user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await get_or_create_entitlements(db, current_user.id)
@router.get("/users/me", response_model=UserProfileResponse)
async def get_my_profile(current_user=Depends(get_current_user)):
    return current_user


class EnsureProfileRequest(BaseModel):
    first_name: str | None = Field(default=None, max_length=100)


@router.post("/users/ensure", response_model=UserProfileResponse)
async def ensure_my_profile(
    payload: EnsureProfileRequest,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: AsyncSession = Depends(get_db),
):
    """Get-or-create the caller's profile row (idempotent).

    Covers signups whose Supabase-side profile trigger never fired: the
    first call provisions the row owned by the JWT subject, later calls
    return it. A supplied first_name is stored on creation and backfills
    a missing one; it never overwrites an existing name.
    """
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        token_payload = decode_supabase_token(credentials.credentials)
        user_id = uuid.UUID(str(token_payload.get("sub")))
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
    await set_request_user(db, user_id)
    await lock_identity_lifecycle(db, user_id)
    if await identity_was_deleted(db, user_id):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="This account has been deleted",
        )
    name = (payload.first_name or "").strip()[:100] or None
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is not None:
        if user.first_name is None and name is not None:
            user.first_name = name
            await db.commit()
        return user
    user = User(id=user_id, first_name=name)
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        await lock_identity_lifecycle(db, user_id)
        if await identity_was_deleted(db, user_id):
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="This account has been deleted",
            )
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User profile not found",
            )
    return user


@router.delete("/auth/me")
async def delete_my_account(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: AsyncSession = Depends(get_db),
):
    """Delete the caller's account and all application data.

    Uses token authentication instead of get_current_user so a repeated
    request can retry Supabase Auth identity removal after application data
    has been deleted. A persistent tombstone blocks profile recreation;
    the client must sign out locally and cancel scheduled notifications.
    """
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        payload = decode_supabase_token(credentials.credentials)
        user_id = uuid.UUID(str(payload.get("sub")))
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
    await set_request_user(db, user_id)
    try:
        return await delete_user_account(db, user_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Account deletion failed; it is safe to retry",
        )
