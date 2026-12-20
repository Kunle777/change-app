import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import Enum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.braindump.models import BrainDump
from app.checkins.models import CheckIn
from app.tasks.models import Task, TaskEvent, TaskEventOutbox
from app.users.models import User

logger = logging.getLogger(__name__)
DEFAULT_TIMEZONE = "Africa/Lagos"


class FreshnessTier(str, Enum):
    FRESH = "fresh"
    AGING = "aging"
    STALE = "stale"
    DORMANT = "dormant"


@dataclass
class DataFreshness:
    days_since_task_activity: int | None
    days_since_checkin: int | None
    days_since_brain_dump: int | None
    tier: FreshnessTier

    def to_prompt_line(self) -> str:
        parts = [
            f"tasks: {self._describe(self.days_since_task_activity)}",
            f"check-ins: {self._describe(self.days_since_checkin)}",
            f"brain dumps: {self._describe(self.days_since_brain_dump)}",
        ]
        return "Recent activity — " + "; ".join(parts) + "."

    @staticmethod
    def _describe(days: int | None) -> str:
        if days is None:
            return "no history yet"
        if days == 0:
            return "today"
        if days == 1:
            return "1 day ago"
        return f"{days} days ago"


def effective_timezone_name(user) -> str:
    """Best-known timezone for a loaded user, without a database query.

    Route entries holding the authenticated User must pass this down
    instead of None: re-resolving a value we already hold costs a full
    pooler round trip per call, and chat fans out to three resolves.
    """
    return user.last_active_timezone or DEFAULT_TIMEZONE


def apply_request_timezone(user, timezone_name: str | None) -> str:
    """Effective timezone for one request, refreshing the stored zone.

    A valid per-request zone wins and is written back to the loaded user
    (persisted by the request's own commits) so later reads — overdue
    queries, freshness, date endpoints — stop using the stale value after
    travel. Invalid or missing zones fall back to the stored zone, then
    Lagos; stored UTC timestamps are never rewritten, only reinterpreted
    for display and day boundaries.
    """
    stored = getattr(user, "last_active_timezone", None) or DEFAULT_TIMEZONE
    if not timezone_name:
        return stored
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        logger.warning("Invalid per-request timezone; using the stored zone")
        return stored
    if timezone_name != getattr(user, "last_active_timezone", None):
        user.last_active_timezone = timezone_name
    return timezone_name


async def resolve_user_timezone(
    db: AsyncSession,
    user_id: uuid.UUID,
    timezone_name: str | None = None,
) -> ZoneInfo:
    if timezone_name:
        try:
            return ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError:
            logger.warning("Invalid user timezone; trying the stored timezone")

    result = await db.execute(
        select(User.last_active_timezone).where(User.id == user_id)
    )
    stored_timezone = result.scalar_one_or_none()
    if stored_timezone:
        try:
            return ZoneInfo(stored_timezone)
        except ZoneInfoNotFoundError:
            logger.warning("Invalid stored user timezone; using %s", DEFAULT_TIMEZONE)

    return ZoneInfo(DEFAULT_TIMEZONE)


def _days_since(
    most_recent: datetime | None,
    user_timezone: ZoneInfo,
    local_today: date,
) -> int | None:
    if most_recent is None:
        return None
    if most_recent.tzinfo is None:
        most_recent = most_recent.replace(tzinfo=timezone.utc)
    activity_date = most_recent.astimezone(user_timezone).date()
    return max((local_today - activity_date).days, 0)


async def compute_data_freshness(
    db: AsyncSession,
    user_id: uuid.UUID,
    timezone_name: str | None = None,
) -> DataFreshness:
    user_timezone = await resolve_user_timezone(db, user_id, timezone_name)
    local_today = datetime.now(user_timezone).date()

    task_activity = union_all(
        select(TaskEvent.occurred_at.label("activity_at")).where(
            TaskEvent.user_id == user_id
        ),
        select(TaskEventOutbox.occurred_at.label("activity_at")).where(
            TaskEventOutbox.user_id == user_id
        ),
        select(Task.created_at.label("activity_at")).where(Task.user_id == user_id),
        select(Task.completed_at.label("activity_at")).where(
            Task.user_id == user_id,
            Task.completed_at.is_not(None),
        ),
        select(Task.deleted_at.label("activity_at")).where(
            Task.user_id == user_id,
            Task.deleted_at.is_not(None),
        ),
    ).subquery("task_activity")

    # One round trip for all three recency signals: each MAX is a scalar
    # subquery over the same user-scoped sources as before, so RLS and the
    # resulting values are unchanged.
    row = (
        await db.execute(
            select(
                select(func.max(task_activity.c.activity_at)).scalar_subquery(),
                select(func.max(CheckIn.created_at))
                .where(CheckIn.user_id == user_id)
                .scalar_subquery(),
                select(func.max(BrainDump.created_at))
                .where(BrainDump.user_id == user_id)
                .scalar_subquery(),
            )
        )
    ).one()
    task_max, checkin_max, dump_max = row
    days_tasks = _days_since(task_max, user_timezone, local_today)
    days_checkin = _days_since(checkin_max, user_timezone, local_today)
    days_dump = _days_since(dump_max, user_timezone, local_today)

    best = min(
        (days for days in (days_tasks, days_checkin, days_dump) if days is not None),
        default=None,
    )
    return DataFreshness(
        days_since_task_activity=days_tasks,
        days_since_checkin=days_checkin,
        days_since_brain_dump=days_dump,
        tier=_tier_for(best),
    )


def _tier_for(days: int | None) -> FreshnessTier:
    if days is None:
        return FreshnessTier.DORMANT
    if days <= 2:
        return FreshnessTier.FRESH
    if days <= 7:
        return FreshnessTier.AGING
    if days <= 21:
        return FreshnessTier.STALE
    return FreshnessTier.DORMANT
