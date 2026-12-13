from sqlalchemy.ext.asyncio import AsyncSession
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.users.models import User
from app.users.entitlements_models import FeatureEntitlements


async def record_daily_activity(db: AsyncSession, user_id, timezone_name: str) -> dict:
    """Count at most one active day for the user's device-local calendar date."""
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as error:
        raise ValueError("timezone must be a valid IANA time zone") from error
    today = datetime.now(zone).date()
    result = await db.execute(select(User).where(User.id == user_id).with_for_update())
    user = result.scalar_one()
    last_active = user.last_active_date
    timezone_changed = user.last_active_timezone != timezone_name
    if last_active != today:
        user.current_streak = user.current_streak + 1 if last_active == today - timedelta(days=1) else 1
        user.longest_streak = max(user.longest_streak, user.current_streak)
        user.last_active_date = today
    if timezone_changed:
        user.last_active_timezone = timezone_name
    if last_active != today or timezone_changed:
        # No refresh: the row was fully loaded above, every returned field
        # is assigned here, and no trigger rewrites users rows on UPDATE.
        await db.flush()
        await db.commit()
    return {
        "current_streak": user.current_streak,
        "longest_streak": user.longest_streak,
        "last_active_date": user.last_active_date.isoformat() if user.last_active_date else None,
        "timezone": user.last_active_timezone,
    }


async def get_activity_streak(db: AsyncSession, user_id) -> dict:
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one()
    return {
        "current_streak": user.current_streak,
        "longest_streak": user.longest_streak,
        "last_active_date": user.last_active_date.isoformat() if user.last_active_date else None,
        "timezone": user.last_active_timezone,
    }


async def update_fcm_token(db: AsyncSession, user: User, token: str) -> User:
    user.fcm_token = token
    db.add(user)
    # No refresh: the caller passes a fully loaded user row, the only
    # change is assigned here, and no trigger rewrites users rows.
    await db.flush()
    await db.commit()
    return user


async def get_or_create_entitlements(db: AsyncSession, user_id) -> FeatureEntitlements:
    result = await db.execute(
        select(FeatureEntitlements).where(FeatureEntitlements.user_id == user_id)
    )
    ent = result.scalar_one_or_none()
    if ent is None:
        ent = FeatureEntitlements(user_id=user_id)
        db.add(ent)
        await db.flush()
        await db.refresh(ent)
        await db.commit()
    return ent


async def set_country_code(
    db: AsyncSession, user_id, country_code: str
) -> FeatureEntitlements:
    country_code = country_code.upper()

    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one()
    user.country_code = country_code

    ent = await get_or_create_entitlements(db, user_id)
    # No refresh: ent is unchanged since get_or_create returned it fully
    # loaded, and feature_entitlements has no row-rewriting trigger.
    await db.flush()
    await db.commit()
    return ent
