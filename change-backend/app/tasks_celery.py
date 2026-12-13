import asyncio
import logging
from datetime import datetime, timezone
from dateutil.relativedelta import relativedelta
from celery_app import celery_app
from app.celery_database import maintenance_db_session
from sqlalchemy.ext.asyncio import AsyncSession
from app.tasks.models import Task, StatusEnum, TaskEventType
from app.tasks.service import (
    get_completed_recurring_tasks,
    record_overdue_task_events as record_overdue_events,
)
from app.tasks.task_event_service import deliver_task_event_outbox
from app.tasks.recurrence_service import generate_recurring_task_occurrences
from app.tasks.task_event_service import log_task_event
from sqlalchemy import select

logger = logging.getLogger(__name__)


@celery_app.task(name="app.tasks_celery.check_reminders")
def check_reminders():
    """Acknowledge legacy queue messages; reminders are device-local."""
    logger.info(
        "Ignoring legacy server reminder task; device-local notifications own delivery"
    )


async def _record_overdue_task_events_async():
    async with maintenance_db_session("app.tasks_celery.record_overdue_task_events_job") as db:
        await record_overdue_events(db)


@celery_app.task(name="app.tasks_celery.record_overdue_task_events_job")
def record_overdue_task_events_job():
    asyncio.run(_record_overdue_task_events_async())


async def _deliver_task_event_outbox_async():
    async with maintenance_db_session("app.tasks_celery.deliver_task_event_outbox_job") as db:
        await deliver_task_event_outbox(db)


@celery_app.task(name="app.tasks_celery.deliver_task_event_outbox_job")
def deliver_task_event_outbox_job():
    asyncio.run(_deliver_task_event_outbox_async())


async def _spawn_recurring_async(db: AsyncSession):
    # New recurring tasks are generated ahead in a bounded, idempotent window.
    await generate_recurring_task_occurrences(db, horizon_days=30)

    # Preserve older recurrence rows created before task_series existed.
    legacy_tasks = await get_completed_recurring_tasks(db)
    for task in legacy_tasks:
        base = task.due_date or task.completed_at
        if base.tzinfo is None:
            base = base.replace(tzinfo=timezone.utc)
        if task.recurrence == "daily":
            next_due = base + relativedelta(days=1)
            next_reminder = task.reminder_time + relativedelta(days=1) if task.reminder_time else None
        elif task.recurrence == "weekly":
            next_due = base + relativedelta(weeks=1)
            next_reminder = task.reminder_time + relativedelta(weeks=1) if task.reminder_time else None
        else:
            next_due = base + relativedelta(months=1)
            next_reminder = task.reminder_time + relativedelta(months=1) if task.reminder_time else None
        next_task = Task(
            user_id=task.user_id,
            title=task.title,
            description=task.description,
            priority=task.priority,
            status=StatusEnum.pending,
            recurrence=task.recurrence,
            due_date=next_due,
            due_date_is_all_day=task.due_date_is_all_day,
            reminder_time=next_reminder,
            calendar_sync=task.calendar_sync,
        )
        db.add(next_task)
        await db.flush()
        await log_task_event(db, user_id=task.user_id, task_id=next_task.id, event_type=TaskEventType.CREATED)
        task.recurrence_processed = True
    await db.commit()


async def _spawn_recurring_tasks_async():
    async with maintenance_db_session("app.tasks_celery.spawn_recurring_task_job") as db:
        await _spawn_recurring_async(db)


@celery_app.task(name="app.tasks_celery.spawn_recurring_task_job")
def spawn_recurring_task_job():
    asyncio.run(_spawn_recurring_tasks_async())
