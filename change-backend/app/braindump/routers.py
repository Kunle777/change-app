import logging
import uuid
from fastapi import APIRouter, Depends, HTTPException, Request, status

logger = logging.getLogger(__name__)
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.users.models import User
from app.users.dependencies import get_current_user
from app.braindump.schemas import (
    BrainDumpCreate,
    BrainDumpResponse,
    BrainDumpUpdate,
    ConvertRequest,
    ParseDumpResponse,
)
from app.braindump import service
from app.tasks.schemas import TaskResponse
from app.ai import service as ai_service
from app.braindump.detector import looks_like_possible_task
from app.memory.policy import ai_processing_allowed
from app.ai.errors import AIRequestError, classify_ai_failure
from app.ai.freshness_service import effective_timezone_name
from app.users.security import limiter

router = APIRouter(prefix="/api/braindump", tags=["Brain Dump"])

TaskResponseModel = TaskResponse

@router.post("", response_model=BrainDumpResponse)
async def create_dump_route(data: BrainDumpCreate, db=Depends(get_db), current_user=Depends(get_current_user)):
    dump = await service.create_brain_dump(db, data, current_user.id)
    response = BrainDumpResponse.model_validate(dump)
    response.possible_task = looks_like_possible_task(dump.content)
    return response

@router.get("", response_model=list[BrainDumpResponse])
async def get_dumps_route(db=Depends(get_db), current_user=Depends(get_current_user)):
    dumps = await service.get_brain_dumps_for_user(db, current_user.id)
    responses = []
    for dump in dumps:
        response = BrainDumpResponse.model_validate(dump)
        response.possible_task = looks_like_possible_task(dump.content)
        responses.append(response)
    return responses

@router.delete("/{dump_id}")
async def delete_dump_route(dump_id: uuid.UUID, db=Depends(get_db), current_user=Depends(get_current_user)):
    result = await service.delete_brain_dump(db, dump_id, current_user.id)
    if result is None:
        raise HTTPException(status_code=404, detail="Brain dump not found")
    return {"message": "Deleted successfully"}

@router.patch("/{dump_id}", response_model=BrainDumpResponse)
async def update_dump_route(
    dump_id: uuid.UUID,
    data: BrainDumpUpdate,
    db=Depends(get_db),
    current_user=Depends(get_current_user),
):
    dump = await service.update_brain_dump(db, dump_id, data, current_user.id)
    if dump is None:
        raise HTTPException(status_code=404, detail="Brain dump not found")
    response = BrainDumpResponse.model_validate(dump)
    response.possible_task = looks_like_possible_task(dump.content)
    return response

@router.post("/{dump_id}/parse", response_model=ParseDumpResponse)
@limiter.limit("20/minute")
async def parse_dump_route(dump_id: uuid.UUID, request: Request, db=Depends(get_db), current_user=Depends(get_current_user)):
    access = await ai_processing_allowed(db, current_user.id, user=current_user)
    if not access.allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI features are turned off for this account",
        )
    if not await ai_service.consume_usage(db, current_user.id):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Daily AI limit reached")

    try:
        async with ai_service.guarded_usage(db, current_user.id):
            result = await service.parse_dump(
                db, dump_id, current_user.id,
                effective_timezone_name(current_user),
            )
    except (AIRequestError, HTTPException):
        raise
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(error)) from error
    except Exception as error:
        failure = classify_ai_failure(error)
        logger.error(
            "Dump parse failed category=%s request_id=%s",
            failure.code,
            request.state.request_id,
        )
        raise AIRequestError(failure, request.state.request_id) from error
    if result is None:
        try:
            await ai_service.refund_usage(db, current_user.id)
        except Exception:
            logger.exception("AI usage refund failed")
        raise HTTPException(status_code=404, detail="Brain dump not found")
    return {"suggestions": result}


@router.post("/{dump_id}/convert", response_model=list[TaskResponseModel])
async def convert_dump_route(
    dump_id: uuid.UUID,
    data: ConvertRequest,
    db=Depends(get_db),
    current_user=Depends(get_current_user),
):
    suggestions = [item.model_dump() for item in data.suggestions]
    result = await service.convert_to_task(
        db,
        dump_id,
        current_user.id,
        suggestions,
        current_user.last_active_timezone or "Africa/Lagos",
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Brain dump not found")

    return result
