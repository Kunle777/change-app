import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.models import AIInteraction
from app.braindump.models import BrainDump
from app.checkins.models import CheckIn
from app.memory.sources import CONVERSATION_SOURCE, DURABLE_USER_STATEMENT_SQL
from app.memory.config import EMBEDDING_DIM, EMBEDDING_MODEL
from app.memory.embedding import embed_texts
from app.memory.models import MemoryChunk, MemoryIndexAttempt
from app.memory.policy import MemoryAccess, decide_memory, memory_access
from app.memory.service import (
    content_hash,
    delete_source_chunks,
    to_pgvector,
    upsert_chunk,
)
from app.memory.sources import load_source


logger = logging.getLogger(__name__)


async def ai_allowed(db: AsyncSession, user_id: uuid.UUID) -> bool:
    return (await memory_access(db, user_id)).allowed


async def _lock_ai_allowed(db: AsyncSession, user_id: uuid.UUID) -> MemoryAccess:
    row = (
        await db.execute(
            text(
                "SELECT u.personal_memory_enabled, fe.ai_enabled, u.ai_processing_enabled "
                "FROM users u "
                "LEFT JOIN feature_entitlements fe ON fe.user_id = u.id "
                # OF u: PostgreSQL rejects a bare FOR SHARE on the nullable
                # side of an outer join; lock only the users row we own.
                "WHERE u.id = :user_id FOR SHARE OF u"
            ),
            {"user_id": user_id},
        )
    ).first()
    if row is None:
        return MemoryAccess(False, "no_user")
    return decide_memory(*row)


async def _delete_user_chunks(db: AsyncSession, user_id: uuid.UUID) -> int:
    result = await db.execute(
        text("DELETE FROM memory_chunks WHERE user_id = :user_id"),
        {"user_id": user_id},
    )
    return result.rowcount or 0


async def index_source(
    db: AsyncSession,
    *,
    source_type: str,
    source_id: uuid.UUID,
    user_id: uuid.UUID,
) -> int:
    access = await memory_access(db, user_id)
    if not access.allowed:
        if access.reason == "consent_off":
            logger.info(
                "Memory indexing skipped: AI processing consent is off; existing chunks kept"
            )
            return 0
        logger.info(
            "Memory indexing skipped because AI is disabled or no entitlement exists"
        )
        await _delete_user_chunks(db, user_id)
        await db.commit()
        return 0

    loaded = await load_source(
        db,
        source_type=source_type,
        source_id=source_id,
        user_id=user_id,
    )
    if loaded is None:
        return 0
    contents, source_created_at, _ = loaded
    if not contents:
        await delete_source_chunks(
            db,
            source_type=source_type,
            source_id=source_id,
            user_id=user_id,
        )
        await db.commit()
        return 0

    existing_rows = (
        await db.execute(
            text(
                "SELECT chunk_index, content_hash, embedding_model FROM memory_chunks "
                "WHERE user_id = :user_id AND source_type = :source_type "
                "AND source_id = :source_id"
            ),
            {
                "user_id": user_id,
                "source_type": source_type,
                "source_id": source_id,
            },
        )
    ).all()
    existing = {
        row.chunk_index: (row.content_hash, row.embedding_model)
        for row in existing_rows
    }
    to_embed = [
        (index, content)
        for index, content in enumerate(contents)
        if existing.get(index) != (content_hash(content), EMBEDDING_MODEL)
    ]

    if to_embed:
        locked = await _lock_ai_allowed(db, user_id)
        if not locked.allowed:
            if locked.reason != "consent_off":
                await _delete_user_chunks(db, user_id)
            await db.commit()
            return 0

        vectors = await embed_texts(
            [content for _, content in to_embed],
            task_type="RETRIEVAL_DOCUMENT",
        )
        if len(vectors) != len(to_embed):
            raise ValueError("Embedding response count did not match pending memory chunks")

        current = await load_source(
            db,
            source_type=source_type,
            source_id=source_id,
            user_id=user_id,
            for_update=True,
        )
        if current is None or current != loaded:
            await delete_source_chunks(
                db,
                source_type=source_type,
                source_id=source_id,
                user_id=user_id,
            )
            await db.commit()
            return 0

        for (chunk_index, content), vector in zip(to_embed, vectors):
            await upsert_chunk(
                db,
                user_id=user_id,
                source_type=source_type,
                source_id=source_id,
                chunk_index=chunk_index,
                content=content,
                vector=vector,
                source_created_at=source_created_at,
            )

    params = {
        "user_id": user_id,
        "source_type": source_type,
        "source_id": source_id,
    }
    await db.execute(
        text(
            "DELETE FROM memory_chunks WHERE user_id = :user_id "
            "AND source_type = :source_type AND source_id = :source_id "
            "AND chunk_index >= :chunk_count"
        ),
        {**params, "chunk_count": len(contents)},
    )
    await db.execute(
        text(
            "UPDATE memory_chunks SET created_at = now() "
            "WHERE user_id = :user_id AND source_type = :source_type "
            "AND source_id = :source_id"
        ),
        params,
    )
    await db.commit()
    return len(to_embed)


def _ai_enabled_for(table_name: str):
    if table_name not in {
        BrainDump.__tablename__,
        CheckIn.__tablename__,
        AIInteraction.__tablename__,
    }:
        raise ValueError("Unsupported memory source table")
    return text(
        "EXISTS (SELECT 1 FROM users u LEFT JOIN feature_entitlements fe ON fe.user_id = u.id "
        f"WHERE u.id = {table_name}.user_id AND u.personal_memory_enabled IS TRUE "
        "AND COALESCE(fe.ai_enabled, TRUE) IS TRUE AND u.ai_processing_enabled IS TRUE)"
    )


async def delete_orphans(db: AsyncSession) -> int:
    result = await db.execute(
        text(
            f"""
            DELETE FROM memory_chunks m
            WHERE (m.source_type = 'brain_dump' AND NOT EXISTS
                     (SELECT 1 FROM {BrainDump.__tablename__} b WHERE b.id = m.source_id))
               OR (m.source_type = 'check_in' AND NOT EXISTS
                     (SELECT 1 FROM {CheckIn.__tablename__} c WHERE c.id = m.source_id))
               OR (m.source_type = 'conversation_user' AND NOT EXISTS
                     (SELECT 1 FROM {AIInteraction.__tablename__} i WHERE i.id = m.source_id))
            """
        )
    )
    attempts_result = await db.execute(
        text(
            """
            DELETE FROM memory_index_attempts a
            WHERE (a.source_type = 'brain_dump' AND NOT EXISTS
                     (SELECT 1 FROM brain_dumps b
                      WHERE b.id = a.source_id AND b.user_id = a.user_id))
               OR (a.source_type = 'check_in' AND NOT EXISTS
                     (SELECT 1 FROM checkins c
                      WHERE c.id = a.source_id AND c.user_id = a.user_id))
               OR (a.source_type = 'conversation_user' AND NOT EXISTS
                     (SELECT 1 FROM ai_interactions i
                      WHERE i.id = a.source_id AND i.user_id = a.user_id))
            """
        )
    )
    await db.commit()
    return (result.rowcount or 0) + (attempts_result.rowcount or 0)


async def delete_chunks_without_permission(db: AsyncSession) -> int:
    result = await db.execute(
        text(
            """
            DELETE FROM memory_chunks mc
            WHERE NOT EXISTS (
                SELECT 1 FROM users u LEFT JOIN feature_entitlements fe ON fe.user_id = u.id
                WHERE u.id = mc.user_id AND u.personal_memory_enabled IS TRUE
                  AND COALESCE(fe.ai_enabled, TRUE) IS TRUE
            )
            """
        )
    )
    attempts_result = await db.execute(
        text(
            """
            DELETE FROM memory_index_attempts ma
            WHERE NOT EXISTS (
                SELECT 1 FROM users u
                LEFT JOIN feature_entitlements fe ON fe.user_id = u.id
                WHERE u.id = ma.user_id
                  AND u.personal_memory_enabled IS TRUE
                  AND COALESCE(fe.ai_enabled, TRUE) IS TRUE
            )
            """
        )
    )
    await db.commit()
    return (result.rowcount or 0) + (attempts_result.rowcount or 0)


async def _record_index_attempts(
    db: AsyncSession,
    work: list[tuple[str, uuid.UUID, uuid.UUID]],
) -> None:
    if not work:
        return
    attempted_at = datetime.now(timezone.utc)
    statement = pg_insert(MemoryIndexAttempt).values(
        [
            {
                "source_type": source_type,
                "source_id": source_id,
                "user_id": user_id,
                "last_attempted_at": attempted_at,
                "attempts": 1,
                "last_error": None,
            }
            for source_type, source_id, user_id in work
        ]
    )
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=["source_type", "source_id"],
            set_={
                "user_id": statement.excluded.user_id,
                "last_attempted_at": attempted_at,
                "attempts": MemoryIndexAttempt.attempts + 1,
                "last_error": None,
            },
        )
    )
    await db.commit()


async def reembed_stale_model_chunks(
    db: AsyncSession,
    *,
    limit: int = 50,
) -> int:
    rows = (
        await db.execute(
            text(
                "SELECT mc.id, mc.content, mc.user_id FROM memory_chunks mc "
                "JOIN users u ON u.id = mc.user_id "
                "LEFT JOIN feature_entitlements fe ON fe.user_id = mc.user_id "
                "WHERE mc.embedding_model <> :model "
                "AND u.personal_memory_enabled IS TRUE "
                "AND COALESCE(fe.ai_enabled, TRUE) IS TRUE "
                "AND u.ai_processing_enabled IS TRUE "
                "ORDER BY mc.created_at LIMIT :limit FOR SHARE OF u"
            ),
            {"model": EMBEDDING_MODEL, "limit": limit},
        )
    ).all()
    if not rows:
        return 0

    vectors = await embed_texts(
        [row.content for row in rows],
        task_type="RETRIEVAL_DOCUMENT",
    )
    if len(vectors) != len(rows):
        raise ValueError("Embedding response count did not match stale memory chunks")
    for row, vector in zip(rows, vectors):
        await db.execute(
            text(
                "UPDATE memory_chunks SET "
                "embedding = CAST(CAST(:embedding AS text) AS vector), "
                "embedding_model = :model, embedding_dim = :dimension, created_at = now() "
                "WHERE id = :id"
            ),
            {
                "embedding": to_pgvector(vector),
                "model": EMBEDDING_MODEL,
                "dimension": EMBEDDING_DIM,
                "id": row.id,
            },
        )
    await db.commit()
    return len(rows)


async def sweep_memory_index(
    db: AsyncSession,
    *,
    limit: int = 50,
) -> dict[str, int]:
    if limit < 1:
        raise ValueError("limit must be positive")

    stats = {
        "unpermitted_deleted": await delete_chunks_without_permission(db),
        "orphans_deleted": await delete_orphans(db),
        "indexed": 0,
        "failed": 0,
        "reembedded": 0,
    }

    first_dump = and_(
        MemoryChunk.source_type == "brain_dump",
        MemoryChunk.source_id == BrainDump.id,
        MemoryChunk.user_id == BrainDump.user_id,
        MemoryChunk.chunk_index == 0,
    )
    dump_attempt = and_(
        MemoryIndexAttempt.source_type == "brain_dump",
        MemoryIndexAttempt.source_id == BrainDump.id,
        MemoryIndexAttempt.user_id == BrainDump.user_id,
    )
    dumps = (
        await db.execute(
            select(BrainDump.id, BrainDump.user_id)
            .select_from(BrainDump)
            .outerjoin(MemoryChunk, first_dump)
            .outerjoin(MemoryIndexAttempt, dump_attempt)
            .where(
                or_(
                    func.length(func.trim(BrainDump.content)) > 0,
                    MemoryChunk.id.is_not(None),
                ),
                _ai_enabled_for(BrainDump.__tablename__),
                or_(
                    MemoryChunk.id.is_(None),
                    BrainDump.updated_at > MemoryChunk.created_at,
                    MemoryChunk.created_at
                    < text("now() - interval '15 minutes'"),
                ),
            )
            .order_by(
                MemoryIndexAttempt.last_attempted_at.asc().nullsfirst(),
                MemoryChunk.created_at.asc().nullsfirst(),
                BrainDump.created_at.asc(),
            )
            .limit(limit)
        )
    ).all()

    first_check_in = and_(
        MemoryChunk.source_type == "check_in",
        MemoryChunk.source_id == CheckIn.id,
        MemoryChunk.user_id == CheckIn.user_id,
        MemoryChunk.chunk_index == 0,
    )
    check_in_attempt = and_(
        MemoryIndexAttempt.source_type == "check_in",
        MemoryIndexAttempt.source_id == CheckIn.id,
        MemoryIndexAttempt.user_id == CheckIn.user_id,
    )
    has_check_in_text = or_(
        func.length(func.trim(func.coalesce(CheckIn.goal_today, ""))) > 0,
        func.length(func.trim(func.coalesce(CheckIn.reflection, ""))) > 0,
    )
    check_ins = (
        await db.execute(
            select(CheckIn.id, CheckIn.user_id)
            .select_from(CheckIn)
            .outerjoin(MemoryChunk, first_check_in)
            .outerjoin(MemoryIndexAttempt, check_in_attempt)
            .where(
                or_(has_check_in_text, MemoryChunk.id.is_not(None)),
                _ai_enabled_for(CheckIn.__tablename__),
                or_(
                    MemoryChunk.id.is_(None),
                    CheckIn.updated_at > MemoryChunk.created_at,
                    MemoryChunk.created_at
                    < text("now() - interval '15 minutes'"),
                ),
            )
            .order_by(
                MemoryIndexAttempt.last_attempted_at.asc().nullsfirst(),
                MemoryChunk.created_at.asc().nullsfirst(),
                CheckIn.created_at.asc(),
            )
            .limit(limit)
        )
    ).all()

    first_conversation = and_(
        MemoryChunk.source_type == CONVERSATION_SOURCE,
        MemoryChunk.source_id == AIInteraction.id,
        MemoryChunk.user_id == AIInteraction.user_id,
        MemoryChunk.chunk_index == 0,
    )
    conversation_attempt = and_(
        MemoryIndexAttempt.source_type == CONVERSATION_SOURCE,
        MemoryIndexAttempt.source_id == AIInteraction.id,
        MemoryIndexAttempt.user_id == AIInteraction.user_id,
    )
    conversations = (
        await db.execute(
            select(AIInteraction.id, AIInteraction.user_id)
            .select_from(AIInteraction)
            .outerjoin(MemoryChunk, first_conversation)
            .outerjoin(MemoryIndexAttempt, conversation_attempt)
            .where(
                or_(
                    func.length(func.trim(AIInteraction.question)) >= 40,
                    AIInteraction.question.op("~*")(DURABLE_USER_STATEMENT_SQL),
                ),
                _ai_enabled_for(AIInteraction.__tablename__),
                or_(
                    MemoryChunk.id.is_(None),
                    MemoryChunk.created_at
                    < text("now() - interval '15 minutes'"),
                ),
            )
            .order_by(
                MemoryIndexAttempt.last_attempted_at.asc().nullsfirst(),
                MemoryChunk.created_at.asc().nullsfirst(),
                AIInteraction.created_at.asc(),
            )
            .limit(limit)
        )
    ).all()

    work = [
        ("brain_dump", row.id, row.user_id)
        for row in dumps
    ] + [
        ("check_in", row.id, row.user_id)
        for row in check_ins
    ] + [
        (CONVERSATION_SOURCE, row.id, row.user_id)
        for row in conversations
    ]

    await _record_index_attempts(db, work)
    for source_type, source_id, user_id in work:
        try:
            await index_source(
                db,
                source_type=source_type,
                source_id=source_id,
                user_id=user_id,
            )
            stats["indexed"] += 1
        except Exception as error:
            await db.rollback()
            stats["failed"] += 1
            logger.exception("Memory indexing failed for source type %s", source_type)
            await db.execute(
                update(MemoryIndexAttempt)
                .where(
                    MemoryIndexAttempt.source_type == source_type,
                    MemoryIndexAttempt.source_id == source_id,
                    MemoryIndexAttempt.user_id == user_id,
                )
                .values(last_error=type(error).__name__[:100])
            )
            await db.commit()

    try:
        stats["reembedded"] = await reembed_stale_model_chunks(db, limit=limit)
    except Exception:
        await db.rollback()
        logger.exception("Memory re-embedding sweep failed")

    return stats
