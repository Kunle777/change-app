import asyncio
import logging
from celery_app import celery_app
from app.celery_database import maintenance_db_session
from sqlalchemy.ext.asyncio import AsyncSession
from app.tasks.service import record_overdue_task_events as record_overdue_events
from app.tasks.task_event_service import deliver_task_event_outbox
from app.tasks.recurrence_service import run_recurring_maintenance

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
    # Single implementation shared with the standalone maintenance runner.
    await run_recurring_maintenance(db, horizon_days=30)


async def _spawn_recurring_tasks_async():
    async with maintenance_db_session("app.tasks_celery.spawn_recurring_task_job") as db:
        await _spawn_recurring_async(db)


@celery_app.task(name="app.tasks_celery.spawn_recurring_task_job")
def spawn_recurring_task_job():
    asyncio.run(_spawn_recurring_tasks_async())
