from pydantic import BaseModel, ConfigDict, Field


class CountryUpdate(BaseModel):
    # ISO 3166-1 alpha-2, e.g. "NG", "US". Rejects malformed values with 422
    # before they can reach the String(2) column.
    country_code: str = Field(pattern=r"^[A-Za-z]{2}$")


class EntitlementsResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    ai_enabled: bool
    brain_dump_enabled: bool
    premium: bool

class UserProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    first_name: str | None
    calendar_sync_enabled: bool = True