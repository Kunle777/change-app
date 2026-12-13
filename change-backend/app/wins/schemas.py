from pydantic import BaseModel, ConfigDict, Field
from datetime import datetime
import uuid


class WinCreate(BaseModel):
    description: str = Field(min_length=1, max_length=4000)


class WinResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    description: str
    created_at: datetime
