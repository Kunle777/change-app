import asyncio
import logging
import uuid

from celery_app import celery_app

from app.celery_database import celery_db_session, maintenance_db_session
from app.db_context import set_request_user
from app.memory.indexer import index_source, sweep_memory_index


logger = logging.getLogger(__name__)


async def _index_source_async(source_type: str, source_id: str, user_id: str) -> int:
    owner_id = uuid.UUID(user_id)
    async with celery_db_session() as db:
        await set_request_user(db, owner_id)
        return await index_source(
            db,
            source_type=source_type,
            source_id=uuid.UUID(source_id),
            user_id=owner_id,
        )


@celery_app.task(name="app.memory.tasks.index_memory_source_job")
def index_memory_source_job(source_type: str, source_id: str, user_id: str) -> int:
    return asyncio.run(_index_source_async(source_type, source_id, user_id))


async def _sweep_memory_index_async() -> dict[str, int]:
    async with maintenance_db_session("app.memory.tasks.sweep_memory_index_job") as db:
        return await sweep_memory_index(db)


@celery_app.task(name="app.memory.tasks.sweep_memory_index_job")
def sweep_memory_index_job() -> dict[str, int]:
    return asyncio.run(_sweep_memory_index_async())


def _publish_index_job(source_type: str, source_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    try:
        index_memory_source_job.delay(source_type, str(source_id), str(user_id))
    except Exception:
        logger.exception(
            "Could not enqueue memory indexing for source type %s; periodic sweep will recover it",
            source_type,
        )
        return False
    return True


# Fire-and-forget publish tasks are retained here until done: the event
# loop holds only a weak reference, so an unreferenced task could be
# garbage-collected before the broker publish runs. The periodic sweep
# still recovers anything this fast path misses.
_PENDING_PUBLISHES: set[asyncio.Task] = set()


def enqueue_memory_source_index(
    *,
    source_type: str,
    source_id: uuid.UUID,
    user_id: uuid.UUID,
) -> bool:
    """Schedule memory indexing without blocking the response.

    The broker publish (measured p50 ~240ms to Upstash, on the event loop)
    runs as a fire-and-forget worker-thread task; failures are logged and
    the periodic sweep recovers them, exactly as before. No caller reads
    the return value, so optimistically reporting True is safe. From a
    synchronous context (no running loop) it publishes inline.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return _publish_index_job(source_type, source_id, user_id)
    task = loop.create_task(
        asyncio.to_thread(_publish_index_job, source_type, source_id, user_id)
    )
    _PENDING_PUBLISHES.add(task)
    task.add_done_callback(_PENDING_PUBLISHES.discard)
    return True
