from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.memory.policy import (
    combined_access,
    set_ai_processing,
    set_personal_memory,
)
from app.users.dependencies import get_current_user
from app.users.models import User

router = APIRouter(prefix="/api/memory", tags=["memory"])


class MemorySetting(BaseModel):
    enabled: bool | None = None
    ai_processing: bool | None = None


@router.get("/settings", summary="Whether ELVYN may remember my saved entries")
async def get_memory_settings(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    access, ai_access = await combined_access(db, user.id, user=user)
    return {
        "enabled": bool(user.personal_memory_enabled),
        "effective": access.allowed,
        "reason": access.reason,
        "ai_processing": bool(user.ai_processing_enabled),
        "ai_effective": ai_access.allowed,
        "ai_reason": ai_access.reason,
    }


@router.patch("/settings", summary="Turn personal memory on or off; off deletes derived memory")
async def update_memory_settings(
    payload: MemorySetting,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if payload.enabled is None and payload.ai_processing is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Provide enabled and/or ai_processing",
        )
    result: dict = {}
    if payload.enabled is not None:
        result.update(await set_personal_memory(db, user.id, payload.enabled))
    else:
        result["enabled"] = bool(user.personal_memory_enabled)
    if payload.ai_processing is not None:
        result.update(await set_ai_processing(db, user.id, payload.ai_processing))
    else:
        result["ai_processing"] = bool(user.ai_processing_enabled)
    return result
