import asyncio
import uuid
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_, or_, func
from app.ai.prompt_builder import build_system_prompt_for_user
from app.tasks.models import (
    Task,
    StatusEnum,
    RecurrenceEnum,
    TaskEvent,
    TaskEventOutbox,
    TaskEventType,
    TaskSeries,
    PriorityEnum,
)
from app.tasks.schemas import TaskCreate, TaskResponse, TaskUpdate, SeriesEditRequest
from app.ai import gemini
from app.ai.safe_text import redact_internal_identifiers
from dateutil.relativedelta import relativedelta
from app.tasks.task_event_service import log_task_event
from app.tasks.recurrence_service import (
    generate_recurring_task_occurrences,
    get_completed_recurring_tasks,
    stop_task_series,
)
from app.users.models import User
from app.memory.policy import lock_ai_processing_access


def _local_day_start_utc(timezone_name: str | None, target_date: date | None = None) -> datetime:
    zone = ZoneInfo(timezone_name or "Africa/Lagos")
    local_date = target_date or datetime.now(zone).date()
    return datetime.combine(local_date, time.min, tzinfo=zone).astimezone(timezone.utc)


async def edit_task_series(
    db: AsyncSession,
    task_id: uuid.UUID,
    user_id: uuid.UUID,
    edit: SeriesEditRequest,
):
    task = await get_task_by_id(db, task_id, user_id)
    if task is None:
        return None
    if task.series_id is None:
        return False

    series_result = await db.execute(
        select(TaskSeries).where(TaskSeries.id == task.series_id, TaskSeries.user_id == user_id).with_for_update()
    )
    series = series_result.scalar_one_or_none()
    if series is None:
        return False

    if edit.scope == "occurrence":
        targets = [task]
    else:
        query = select(Task).where(Task.series_id == series.id, Task.is_deleted.is_(False))
        if edit.scope == "this_and_future":
            query = query.where(
                Task.status == StatusEnum.pending,
                Task.occurrence_date >= task.occurrence_date,
            )
        target_result = await db.execute(query)
        targets = target_result.scalars().all()

        # Future generated occurrences inherit these values from the series.
        series.title = edit.title
        series.description = edit.description
        series.priority = edit.priority.name

    for occurrence in targets:
        occurrence.title = edit.title
        occurrence.description = edit.description
        occurrence.priority = edit.priority

    # No refresh: every response field was loaded by get_task_by_id or
    # assigned above, and no trigger rewrites tasks rows on UPDATE.
    await db.flush()
    await db.commit()
    return task

def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc)

async def create_task(
    db: AsyncSession,
    task_data: TaskCreate,
    user_id: uuid.UUID,
    *,
    commit: bool = True,
    client_request_key: uuid.UUID | None = None,
):
    rule = task_data.recurrence_rule
    series = None
    if rule is not None:
        series = TaskSeries(
            user_id=user_id,
            title=task_data.title,
            description=task_data.description,
            priority=task_data.priority.name,
            frequency=rule.frequency,
            interval=rule.interval,
            days_of_week=rule.days_of_week,
            start_date=rule.start_date,
            local_time=rule.local_time,
            timezone=rule.timezone,
            end_date=rule.end_date,
            occurrence_limit=rule.occurrence_limit,
            generated_count=1,
            calendar_sync=task_data.calendar_sync,
            is_active=rule.occurrence_limit != 1,
        )
        db.add(series)
        await db.flush()

    recurrence = series.frequency if series else (task_data.recurrence.name if task_data.recurrence else None)
    due_date = task_data.due_date
    reminder_time = task_data.reminder_time
    if series:
        zone = ZoneInfo(series.timezone)
        due_date = datetime.combine(series.start_date, series.local_time or time.max, tzinfo=zone)
        if series.local_time is not None:
            reminder_time = datetime.combine(series.start_date, series.local_time, tzinfo=zone)
    db_task = Task(
        user_id=user_id,
        title=task_data.title,
        priority=task_data.priority,
        status=task_data.status,
        priority_reminder=task_data.priority_reminder,
        description=task_data.description,
        due_date=_utc(due_date),
        due_date_is_all_day=(
            (
                series.local_time is None
                if series is not None
                else task_data.due_date_is_all_day
            )
            if due_date is not None
            else False
        ),
        reminder_time=_utc(reminder_time),
        recurrence=recurrence,
        series_id=series.id if series else None,
        occurrence_date=series.start_date if series else None,
        calendar_sync=task_data.calendar_sync,
        client_request_key=client_request_key,
    )
    db.add(db_task)
    await db.flush()
    await log_task_event(
        db,
        user_id=user_id,
        task_id=db_task.id,
        event_type=TaskEventType.CREATED,
    )
    if series is not None:
        # Materialize the window immediately so calendar dates exist
        # without waiting for the hourly runner; same transaction, so a
        # failure rolls the series back with its occurrences.
        await generate_recurring_task_occurrences(
            db, only_series_id=series.id, commit=False
        )
    if commit:
        await db.flush()
        await db.refresh(db_task)
        await db.commit()
    else:
        await db.flush()
    return db_task


async def _find_task_by_request_key(
    db: AsyncSession, user_id: uuid.UUID, request_key: uuid.UUID
):
    result = await db.execute(
        select(Task).where(
            Task.user_id == user_id,
            Task.client_request_key == request_key,
        )
    )
    return result.scalar_one_or_none()


async def create_task_idempotent(
    db: AsyncSession,
    task_data: TaskCreate,
    user_id: uuid.UUID,
    request_key: uuid.UUID,
) -> tuple:
    """Create one task per client request key; retries return the original.

    Returns (task, created). Ownership is part of the lookup, so a key only
    ever replays its own user's submission. Two concurrent identical
    submissions serialize on the partial unique index: the loser rolls back
    and returns the winner's row instead of a duplicate.
    """
    existing = await _find_task_by_request_key(db, user_id, request_key)
    if existing is not None:
        return existing, False
    try:
        task = await create_task(
            db, task_data, user_id, client_request_key=request_key
        )
    except IntegrityError:
        await db.rollback()
        existing = await _find_task_by_request_key(db, user_id, request_key)
        if existing is None:
            raise
        return existing, False
    return task, True

async def get_tasks_for_user(db: AsyncSession, user_id: uuid.UUID):
    cutoff = datetime.now(timezone.utc) - timedelta(days=7)
    result = await db.execute(
        select(Task).where(
            Task.user_id == user_id,
            Task.is_deleted.is_(False),
            or_(
                Task.status != StatusEnum.completed,
                Task.completed_at >= cutoff,
                Task.completed_at.is_(None),
            )
        )
    )
    return result.scalars().all()


async def get_calendar_sync_tasks(db: AsyncSession, user_id: uuid.UUID):
    """Every task carrying device-calendar intent, any status.

    The device reconciler needs completed/cancelled/deleted rows too, so it
    can remove their events. The set is opt-in and small by construction.
    """
    result = await db.execute(
        select(Task).where(
            Task.user_id == user_id,
            Task.calendar_sync.is_(True),
        )
    )
    return result.scalars().all()


async def get_undated_tasks(db: AsyncSession, user_id: uuid.UUID):
    result = await db.execute(
        select(Task)
        .where(
            Task.user_id == user_id,
            Task.is_deleted.is_(False),
            Task.status.in_([StatusEnum.pending, StatusEnum.in_progress]),
            Task.due_date.is_(None),
        )
        .order_by(Task.created_at.desc())
    )
    return result.scalars().all()


async def get_upcoming_tasks(db: AsyncSession, user_id: uuid.UUID, days: int = 14):
    now = datetime.now(timezone.utc)
    end = now + timedelta(days=days)
    result = await db.execute(
        select(Task).where(
            Task.user_id == user_id,
            Task.is_deleted.is_(False),
            Task.status == StatusEnum.pending,
            Task.reminder_time.is_not(None),
            Task.reminder_time >= now,
            Task.reminder_time <= end,
        )
    )
    return result.scalars().all()

async def get_task_by_id(
    db: AsyncSession,
    task_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    for_update: bool = False,
):
    query = select(Task).where(
        Task.id == task_id,
        Task.user_id == user_id,
        Task.is_deleted.is_(False),
    )
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(query)
    return result.scalar_one_or_none()


async def update_task(
    db: AsyncSession,
    task_id: uuid.UUID,
    task_data: TaskUpdate,
    user_id: uuid.UUID,
    *,
    commit: bool = True,
):
    update_data = task_data.model_dump(exclude_unset=True)
    db_task = await get_task_by_id(
        db,
        task_id,
        user_id,
        for_update="status" in update_data,
    )
    if not db_task:
        return None
    
    old_due_date = db_task.due_date
    old_reminder_time = db_task.reminder_time
    old_status = db_task.status
    if "due_date" in update_data and "due_date_is_all_day" not in update_data:
        update_data["due_date_is_all_day"] = None
    for var, value in update_data.items():
        if var == "recurrence" and value is not None:
            value = value.name
        if var in ("due_date", "reminder_time") and value is not None:
            value = _utc(value)
        setattr(db_task, var, value)

    if db_task.status == StatusEnum.completed:
        if old_status != StatusEnum.completed or db_task.completed_at is None:
            db_task.completed_at = datetime.now(timezone.utc)
    elif db_task.completed_at is not None:
        db_task.completed_at = None

    if old_reminder_time != db_task.reminder_time:
        db_task.is_reminder_sent = False
    
    if old_status != StatusEnum.completed and db_task.status == StatusEnum.completed:
        await log_task_event(
            db,
            user_id=user_id,
            task_id=db_task.id,
            event_type=TaskEventType.COMPLETED,
        )
    elif old_status != StatusEnum.cancelled and db_task.status == StatusEnum.cancelled:
        await log_task_event(
            db,
            user_id=user_id,
            task_id=db_task.id,
            event_type=TaskEventType.CANCELLED,
        )
    if old_due_date != db_task.due_date:
        await log_task_event(
            db,
            user_id=user_id,
            task_id=db_task.id,
            event_type=TaskEventType.DEADLINE_CHANGED,
            metadata={
                "old_due": old_due_date.isoformat() if old_due_date else None,
                "new_due": db_task.due_date.isoformat() if db_task.due_date else None,
            },
        )
    if old_reminder_time != db_task.reminder_time:
        await log_task_event(
            db,
            user_id=user_id,
            task_id=db_task.id,
            event_type=TaskEventType.RESCHEDULED,
            metadata={
                "old_reminder_time": old_reminder_time.isoformat() if old_reminder_time else None,
                "new_reminder_time": db_task.reminder_time.isoformat() if db_task.reminder_time else None,
            },
        )
    if commit:
        # No refresh: every response field was loaded by get_task_by_id or
        # assigned above, and no trigger rewrites tasks rows on UPDATE.
        await db.flush()
        await db.commit()
    else:
        await db.flush()
    return db_task


async def delete_task(db: AsyncSession, task_id: uuid.UUID, user_id: uuid.UUID):
    db_task = await get_task_by_id(db, task_id, user_id)
    if not db_task:
        return None
    
    if db_task.series_id is not None:
        db_task.is_deleted = True
        db_task.deleted_at = datetime.now(timezone.utc)
        db_task.status = StatusEnum.cancelled
        await log_task_event(
            db,
            user_id=user_id,
            task_id=db_task.id,
            event_type=TaskEventType.CANCELLED,
            metadata={"series_id": str(db_task.series_id), "hard_deleted": False},
        )
    else:
        await db.delete(db_task)
        await db.flush()
        await log_task_event(
            db,
            user_id=user_id,
            event_type=TaskEventType.CANCELLED,
            metadata={"deleted_task_id": str(task_id), "hard_deleted": True},
        )
    await db.commit()
    return db_task


def _end_of_local_day_utc(local_date: date, timezone_name: str | None) -> datetime:
    """Return 23:59:59.999000 of local_date stored as UTC (matches frontend convention)."""
    zone = ZoneInfo(timezone_name or "Africa/Lagos")
    end_local = datetime(
        local_date.year, local_date.month, local_date.day,
        23, 59, 59, 999000, tzinfo=zone,
    )
    return end_local.astimezone(timezone.utc)


async def snooze_task(
    db: AsyncSession,
    task_id: uuid.UUID,
    user_id: uuid.UUID,
    snoozed_until: datetime | None = None,
    timezone_name: str | None = None,
):
    db_task = await get_task_by_id(db, task_id, user_id)
    if not db_task:
        return None

    if timezone_name is None:
        tz_result = await db.execute(select(User.last_active_timezone).where(User.id == user_id))
        tz_name: str | None = tz_result.scalar_one_or_none()
    else:
        tz_name = timezone_name

    new_reminder = _utc(snoozed_until) if snoozed_until else datetime.now(timezone.utc) + timedelta(minutes=10)
    db_task.reminder_time = new_reminder
    db_task.is_reminder_sent = False

    # Move due_date forward when the reminder crosses into a later calendar day.
    old_due = db_task.due_date
    if old_due is not None:
        zone = ZoneInfo(tz_name or "Africa/Lagos")
        reminder_local_date = new_reminder.astimezone(zone).date()
        due_local_date = old_due.astimezone(zone).date()
        if reminder_local_date > due_local_date:
            new_due = _end_of_local_day_utc(reminder_local_date, tz_name)
            db_task.due_date = new_due
            db_task.due_date_is_all_day = True
            await log_task_event(
                db,
                user_id=user_id,
                task_id=db_task.id,
                event_type=TaskEventType.DEADLINE_CHANGED,
                metadata={
                    "old_due": old_due.isoformat(),
                    "new_due": new_due.isoformat(),
                    "reason": "not_now",
                },
            )

    await log_task_event(
        db,
        user_id=user_id,
        task_id=db_task.id,
        event_type=TaskEventType.NOT_NOW,
        metadata={"reminder_time": db_task.reminder_time.isoformat()},
    )
    # No refresh: every response field was loaded by get_task_by_id or
    # assigned above, and no trigger rewrites tasks rows on UPDATE.
    await db.flush()
    await db.commit()
    return db_task


async def get_overdue_tasks(
    db: AsyncSession,
    user_id: uuid.UUID,
    timezone_name: str | None = None,
    limit: int = 20,
) -> dict:
    """Overdue means due strictly before the start of today in the user's zone.

    This is the single definition shared with coaching context
    (`task_context._is_overdue`) and the app (`isTaskOverdue`): past days
    only, for timed and date-only deadlines alike. Callers pass the device
    zone so the day query and the overdue query resolve midnight from the
    same source and no task lands in both.
    """
    start_of_today = _local_day_start_utc(timezone_name)
    base_filter = and_(
        Task.user_id == user_id,
        Task.due_date < start_of_today,
        Task.status.in_([StatusEnum.pending, StatusEnum.in_progress]),
        Task.is_deleted.is_(False),
    )
    count_result = await db.execute(select(func.count()).select_from(Task).where(base_filter))
    total: int = count_result.scalar_one()
    tasks_result = await db.execute(
        select(Task).where(base_filter).order_by(Task.due_date.asc()).limit(limit)
    )
    return {"count": total, "tasks": tasks_result.scalars().all()}


async def record_overdue_task_events(
    db: AsyncSession,
    occurred_before: datetime | None = None,
) -> int:
    """Record each pending task's overdue transition once per due date."""
    cutoff = occurred_before or datetime.now(timezone.utc)
    result = await db.execute(
        select(Task).where(
            Task.is_deleted.is_(False),
            Task.status.in_([StatusEnum.pending, StatusEnum.in_progress]),
            Task.due_date.is_not(None),
            Task.due_date < cutoff,
        )
    )
    overdue_tasks = result.scalars().all()
    task_ids = [task.id for task in overdue_tasks]
    already_recorded: set[tuple[uuid.UUID, str]] = set()
    for event_model in (TaskEvent, TaskEventOutbox):
        for start in range(0, len(task_ids), 1000):
            result = await db.execute(
                select(event_model.task_id, event_model.event_metadata["due_date"].astext).where(
                    event_model.task_id.in_(task_ids[start : start + 1000]),
                    event_model.event_type == TaskEventType.OVERDUE.value,
                )
            )
            already_recorded.update((task_id, due_date) for task_id, due_date in result.all())

    logged = 0
    for task in overdue_tasks:
        normalized_due_date = _utc(task.due_date)
        if normalized_due_date is None:
            continue
        due_date = normalized_due_date.isoformat()
        if (task.id, due_date) in already_recorded:
            continue
        await log_task_event(
            db,
            user_id=task.user_id,
            task_id=task.id,
            event_type=TaskEventType.OVERDUE,
            metadata={"due_date": due_date},
        )
        logged += 1
    await db.commit()
    return logged

async def breakdown_task(
    db: AsyncSession,
    task_id: uuid.UUID,
    user_id: uuid.UUID,
    timezone_name: str | None = None,
):
    task = await get_task_by_id(db, task_id, user_id)
    if task is  None:
        raise ValueError("Task not found ")

    context = (
        f"Task title: {redact_internal_identifiers(task.title)}\n"
        f"Task description: {redact_internal_identifiers(task.description or 'No description provided')}"
    )
    prompt, _ = await build_system_prompt_for_user(
        db,
        user_id,
        "task_help",
        "",
        timezone_name=timezone_name,
        additional_instructions=(
            "Break the supplied task into 3-6 small, concrete, actionable steps. "
            "Respond with only a JSON array of strings, each string one step. "
            "Do not include extra text or markdown formatting."
        ),
    )

    access = await lock_ai_processing_access(db, user_id)
    if not access.allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI features are turned off for this account",
        )
    steps = await asyncio.to_thread(
        gemini.generate_structured, prompt, context_payload=context
    )
    return [redact_internal_identifiers(str(step)) for step in steps]

# NOTE: get_completed_recurring_tasks is implemented in recurrence_service and
# re-exported through the top import, so existing callers and the
# maintenance runner share one copy.


async def mark_task_completed(
    db: AsyncSession, task_id: uuid.UUID, user_id: uuid.UUID, *, commit: bool = True
):
    task = await get_task_by_id(db, task_id, user_id, for_update=True)
    if not task:
        return None
    was_completed = task.status == StatusEnum.completed
    task.status = StatusEnum.completed
    task.completed_at = datetime.now(timezone.utc)
    if not was_completed:
        await log_task_event(
            db,
            user_id=user_id,
            task_id=task.id,
            event_type=TaskEventType.COMPLETED,
        )
    if commit:
        await db.commit()
    return task

async def reschedule_task(
    db: AsyncSession, task_id, user_id, due_date, reminder_time,
    due_date_is_all_day: bool | None = None,
) -> Task | None:
    task = await get_task_by_id(db, task_id, user_id)
    if not task:
        return None
    old_due_date = task.due_date
    old_reminder_time = task.reminder_time
    if due_date is not None:
        task.due_date = _utc(due_date)
        task.due_date_is_all_day = (
            due_date_is_all_day if due_date_is_all_day is not None else None
        )
    if reminder_time is not None:
        task.reminder_time = _utc(reminder_time)
        task.is_reminder_sent = False  # new time needs its own reminder fire
    await log_task_event(
        db,
        user_id=user_id,
        task_id=task.id,
        event_type=TaskEventType.RESCHEDULED,
        metadata={
            "old_due": old_due_date.isoformat() if old_due_date else None,
            "new_due": task.due_date.isoformat() if task.due_date else None,
            "old_reminder_time": old_reminder_time.isoformat() if old_reminder_time else None,
            "new_reminder_time": task.reminder_time.isoformat() if task.reminder_time else None,
        },
    )
    if old_due_date != task.due_date:
        await log_task_event(
            db,
            user_id=user_id,
            task_id=task.id,
            event_type=TaskEventType.DEADLINE_CHANGED,
            metadata={
                "old_due": old_due_date.isoformat() if old_due_date else None,
                "new_due": task.due_date.isoformat() if task.due_date else None,
            },
        )
    # No refresh: every response field was loaded by get_task_by_id or
    # assigned above, and no trigger rewrites tasks rows on UPDATE.
    await db.flush()
    await db.commit()
    return task

async def cancel_task(
    db: AsyncSession,
    task_id,
    user_id,
    *,
    commit: bool = True,
) -> Task | None:
    task = await get_task_by_id(db, task_id, user_id)
    if not task:
        return None
    was_deleted = task.is_deleted
    task.is_deleted = True
    task.deleted_at = datetime.now(timezone.utc)
    if not was_deleted:
        await log_task_event(
            db,
            user_id=user_id,
            task_id=task.id,
            event_type=TaskEventType.CANCELLED,
        )
    if commit:
        # No refresh: every response field was loaded by get_task_by_id or
        # assigned above, and no trigger rewrites tasks rows on UPDATE.
        await db.flush()
        await db.commit()
    else:
        await db.flush()
    return task


async def get_task_dates_for_month(
    db: AsyncSession, user_id, year: int, month: int, timezone_name: str | None = None
) -> list[str]:
    start_day = date(year, month, 1)
    end_day = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    start = _local_day_start_utc(timezone_name, start_day)
    end = _local_day_start_utc(timezone_name, end_day)
    result = await db.execute(
        select(Task.due_date).where(
            Task.user_id == user_id,
            Task.is_deleted.is_(False),
            Task.due_date >= start,
            Task.due_date < end,
        )
    )
    zone = ZoneInfo(timezone_name or "Africa/Lagos")
    return sorted({_utc(d).astimezone(zone).date().isoformat() for d in result.scalars().all() if d})


async def get_tasks_for_date(
    db: AsyncSession,
    user_id,
    target_date: date,
    status_filter: str = "all",
    timezone_name: str | None = None,
) -> list[Task]:
    zone = ZoneInfo(timezone_name or "Africa/Lagos")
    local_today = datetime.now(zone).date()
    if status_filter == "overdue" and target_date >= local_today:
        return []
    start = _local_day_start_utc(timezone_name, target_date)
    end = _local_day_start_utc(timezone_name, target_date + timedelta(days=1))
    query = select(Task).where(
        Task.user_id == user_id,
        Task.is_deleted.is_(False),
        Task.due_date >= start,
        Task.due_date < end,
    )
    if status_filter == "incomplete":
        query = query.where(Task.status.in_([StatusEnum.pending, StatusEnum.in_progress]))
    elif status_filter == "completed":
        query = query.where(Task.status == StatusEnum.completed)
    elif status_filter == "overdue":
        query = query.where(
            Task.status.in_([StatusEnum.pending, StatusEnum.in_progress]),
            Task.due_date < _local_day_start_utc(timezone_name),
        )
    query = query.order_by(Task.status, Task.reminder_time)
    result = await db.execute(query)
    return result.scalars().all()
