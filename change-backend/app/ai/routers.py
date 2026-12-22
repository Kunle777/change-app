import asyncio
import uuid
import time
from collections.abc import AsyncGenerator
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.users.dependencies import get_current_user
from app.users.models import User
from app.users.security import limiter
from app.ai.schemas import (
    ChatRequest,
    ChatResponse,
    ConversationDetail,
    ConversationSummary,
    GeminiTtsRequest,
    GeminiTtsResponse,
    GeminiTtsStreamTicket,
    PendingActionSummary,
)
from app.ai import service
from app.ai import context_service
from app.ai import action_service
from app.ai import gemini
from app.memory.policy import ai_processing_allowed, lock_ai_processing_access
from app.ai.freshness_service import apply_request_timezone, effective_timezone_name
from app.ai.prompt_builder import build_system_prompt_for_user
from app.checkins import service as checkin_service
from app.ai.errors import AIRequestError, classify_ai_failure
import logging


router = APIRouter(
    prefix="/api/ai",
    tags=["AI"],
)
logger = logging.getLogger(__name__)


async def _wait_for_first_tts_chunk(
    request: Request,
    audio_stream: AsyncGenerator[bytes, None],
) -> bytes | None:
    first_chunk = asyncio.create_task(audio_stream.__anext__())
    try:
        while not first_chunk.done():
            if await request.is_disconnected():
                first_chunk.cancel()
                await asyncio.gather(first_chunk, return_exceptions=True)
                await audio_stream.aclose()
                return None
            await asyncio.wait({first_chunk}, timeout=0.1)
        return first_chunk.result()
    except BaseException:
        first_chunk.cancel()
        await asyncio.gather(first_chunk, return_exceptions=True)
        await audio_stream.aclose()
        raise


async def _wav_stream_body(
    first_chunk: bytes,
    audio_stream: AsyncGenerator[bytes, None],
    request_id: str,
) -> AsyncGenerator[bytes, None]:
    try:
        yield gemini.GEMINI_TTS_WAV_STREAM_HEADER + first_chunk
        async for chunk in audio_stream:
            yield chunk
    except gemini.GeminiTtsError as error:
        logger.warning(
            "Gemini TTS stream failed after audio status=%s request_id=%s",
            error.status_code,
            request_id,
        )
        raise
    finally:
        await audio_stream.aclose()


@router.post("/tts", response_model=GeminiTtsResponse)
@limiter.limit("10/minute")
async def generate_tts_route(
    payload: GeminiTtsRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    access = await ai_processing_allowed(db, current_user.id, user=current_user)
    if not access.allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI processing is off. Turn it on in Security & Privacy to use Gemini TTS.",
        )
    access = await lock_ai_processing_access(db, current_user.id)
    if not access.allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI processing is off. Turn it on in Security & Privacy to use Gemini TTS.",
        )
    try:
        audio = await gemini.generate_tts_audio(payload.text, payload.language_mode)
    except gemini.GeminiTtsError as error:
        logger.warning(
            "Gemini TTS failed status=%s request_id=%s",
            error.status_code,
            request.state.request_id,
        )
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error
    logger.info(
        "Gemini TTS generated model=%s voice=%s duration_ms=%s request_id=%s",
        audio["model"],
        audio["voice"],
        audio["duration_ms"],
        request.state.request_id,
    )
    return audio


@router.post("/tts/stream-ticket", response_model=GeminiTtsStreamTicket)
@limiter.limit("10/minute")
async def create_tts_stream_ticket_route(
    payload: GeminiTtsRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    access = await ai_processing_allowed(db, current_user.id, user=current_user)
    if not access.allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI processing is off. Turn it on in Security & Privacy to use Gemini TTS.",
        )
    try:
        ticket = gemini.create_tts_stream_ticket(
            payload.text,
            payload.language_mode,
            str(current_user.id),
        )
    except gemini.GeminiTtsError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error
    return {
        "stream_path": f"/api/ai/tts/stream/{ticket}",
        "model": gemini.GEMINI_TTS_MODEL,
        "voice": gemini.GEMINI_TTS_VOICE,
    }


@router.get("/tts/stream/{ticket}")
@limiter.limit("10/minute")
async def stream_tts_route(
    ticket: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        text, language_mode = gemini.read_tts_stream_ticket(
            ticket,
            str(current_user.id),
        )
    except gemini.GeminiTtsError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error

    access = await lock_ai_processing_access(db, current_user.id)
    if not access.allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI processing is off. Turn it on in Security & Privacy to use Gemini TTS.",
        )

    audio_stream = gemini.stream_tts_audio_pcm(
        text,
        language_mode,
        request_id=request.state.request_id,
    )
    stream_started_at = time.perf_counter()
    try:
        first_chunk = await _wait_for_first_tts_chunk(request, audio_stream)
    except gemini.GeminiTtsError as error:
        logger.warning(
            "Gemini TTS stream failed before audio status=%s request_id=%s",
            error.status_code,
            request.state.request_id,
        )
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error
    except StopAsyncIteration as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Gemini TTS returned no audio.",
        ) from error

    if first_chunk is None:
        return Response(status_code=204)
    logger.info(
        "Gemini TTS stream ready first_audio_ms=%s request_id=%s",
        round((time.perf_counter() - stream_started_at) * 1000),
        request.state.request_id,
    )
    return StreamingResponse(
        _wav_stream_body(
            first_chunk,
            audio_stream,
            request.state.request_id,
        ),
        media_type="audio/wav",
        headers={
            "Cache-Control": "no-store, no-transform",
            "Content-Disposition": "inline; filename=speech.wav",
            "X-Accel-Buffering": "no",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/chat", response_model=ChatResponse)
@limiter.limit("30/minute")
async def chat_with_ai_route(
    payload: ChatRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    background_tasks: BackgroundTasks = None,
):
    # Capture the id up front: the failure path below rolls back, which
    # expires ORM attributes, and touching current_user.id afterwards
    # raises MissingGreenlet instead of refunding (seen live on a 503).
    user_id = current_user.id
    request_timezone = apply_request_timezone(current_user, payload.timezone)
    async with service.idempotency_lock(db, user_id, payload.idempotency_key):
        try:
            access = await ai_processing_allowed(db, user_id, user=current_user)
            if not access.allowed:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="AI features are turned off for this account",
                )
            replay = await service.get_idempotent_chat_response(
                db, user_id, payload.idempotency_key
            )
            if replay is not None:
                if replay.conversation_id is not None and background_tasks is not None:
                    background_tasks.add_task(
                        context_service.update_conversation_summary,
                        user_id,
                        replay.conversation_id,
                    )
                return replay
            if not await service.consume_usage(db, user_id):
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Daily AI limit reached",
                )
            try:
                response = await service.handle_chat(
                    db,
                    current_user,
                    payload.message,
                    payload.conversation_id,
                    request_timezone,
                    payload.idempotency_key,
                    request_id=request.state.request_id,
                )
            except Exception:
                try:
                    await db.rollback()
                except Exception:
                    logger.exception(
                        "AI chat rollback failed request_id=%s",
                        request.state.request_id,
                    )
                try:
                    await service.refund_usage(db, user_id)
                except Exception:
                    logger.exception(
                        "AI usage refund failed request_id=%s",
                        request.state.request_id,
                    )
                raise
            if response.idempotent_replay:
                # Defensive: the request lock normally makes this path unreachable.
                try:
                    await service.refund_usage(db, user_id)
                except Exception:
                    logger.exception(
                        "AI usage refund failed request_id=%s",
                        request.state.request_id,
                    )
            if response.conversation_id is not None and background_tasks is not None:
                background_tasks.add_task(
                    context_service.update_conversation_summary,
                    user_id,
                    response.conversation_id,
                )
            return response
        except (AIRequestError, HTTPException):
            raise
        except ValueError as error:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error)) from error
        except LookupError as error:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(error)) from error
        except Exception as error:
            failure = classify_ai_failure(error)
            logger.error(
                "AI route failed category=%s request_id=%s",
                failure.code,
                request.state.request_id,
            )
            raise AIRequestError(failure, request.state.request_id) from error


@router.get("/conversations", response_model=list[ConversationSummary])
async def list_conversations_route(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await service.list_conversations(db, current_user.id)


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation_route(
    conversation_id: uuid.UUID,
    limit: int = Query(30, ge=1, le=100),
    before_interaction_id: uuid.UUID | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    conversation = await service.get_conversation(
        db,
        current_user.id,
        conversation_id,
        limit=limit,
        before_interaction_id=before_interaction_id,
    )
    if conversation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    return conversation


@router.get("/actions/pending", response_model=list[PendingActionSummary])
async def list_pending_actions_route(
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await action_service.list_pending_actions(db, current_user, conversation_id)


@router.post("/actions/{pending_reference}/confirm")
async def confirm_pending_action_route(
    pending_reference: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        pending_id = await action_service.resolve_action_reference(
            db, current_user, pending_reference
        )
        if pending_id is None:
            return {"status": "error", "retryable": False}
        outcome = await action_service.confirm_pending_action(db, current_user, pending_id)
        try:
            await service.record_card_decision(
                db, current_user, pending_id, "confirm", outcome
            )
        except Exception:
            # The decision already committed; a recording failure must not
            # rewrite the verified outcome, only skip the history turn.
            logger.error(
                "Card confirm recording failed request_id=%s",
                request.state.request_id,
            )
        return outcome
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error)) from error
    except Exception as error:
        failure = classify_ai_failure(error)
        logger.error(
            "Pending action confirmation failed category=%s request_id=%s",
            failure.code,
            request.state.request_id,
        )
        return {"status": "error", "retryable": True}


@router.post("/actions/{pending_reference}/reject")
async def reject_pending_action_route(
    pending_reference: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    pending_id = await action_service.resolve_action_reference(
        db, current_user, pending_reference
    )
    if pending_id is None:
        return {"status": "error", "retryable": False}
    outcome = await action_service.reject_pending_action(db, current_user, pending_id)
    try:
        await service.record_card_decision(
            db, current_user, pending_id, "reject", outcome
        )
    except Exception:
        # The decision already committed; a recording failure must not
        # rewrite the verified outcome, only skip the history turn.
        logger.error("Card reject recording failed")
    return outcome


@router.post("/evening-summary", response_model=ChatResponse)
@limiter.limit("10/minute")
async def evening_summary_route(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        access = await ai_processing_allowed(db, current_user.id, user=current_user)
        if not access.allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="AI features are turned off for this account",
            )
        if not await service.consume_usage(db, current_user.id):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Daily AI limit reached",
            )
        async with service.guarded_usage(db, current_user.id):
            status_data = await checkin_service.get_todays_checkin_status(db, current_user)
            context = (
                f"Today's check-in status: morning done={status_data['morning_done']}; "
                f"evening done={status_data['evening_done']}."
            )
            system_prompt, _ = await build_system_prompt_for_user(
                db,
                current_user.id,
                "daily_review",
                "",
                timezone_name=effective_timezone_name(current_user),
                additional_instructions=(
                    "Give a short, warm, encouraging end-of-day summary in 2-3 sentences. "
                    "Use only the supplied check-in status and recent activity."
                ),
            )
            access = await lock_ai_processing_access(db, current_user.id)
            if not access.allowed:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="AI features are turned off for this account",
                )
            summary = service.sanitize_assistant_response(
                await asyncio.to_thread(
                    gemini.generate_response,
                    system_prompt,
                    context_payload=context,
                )
            )
    except (AIRequestError, HTTPException):
        raise
    except Exception as error:
        failure = classify_ai_failure(error)
        logger.error(
            "Evening summary failed category=%s request_id=%s",
            failure.code,
            request.state.request_id,
        )
        raise AIRequestError(failure, request.state.request_id) from error
    return ChatResponse(intent="general_coaching", message=summary, suggested_actions=[])
