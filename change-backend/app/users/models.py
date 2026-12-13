import enum
import uuid
from datetime import date, datetime
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy import Boolean, JSON, String, DateTime, Date, Integer, ForeignKey, Table,Enum as SQLEnum, func
from app.db_base import Base

# app/users/models.py — additions

class UserTier(str, enum.Enum):
    free = "free"
    premium = "premium"


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
    )
    # remove default=uuid.uuid4 — Supabase Auth generates the ID now, not you
    fcm_token: Mapped[str] = mapped_column(nullable=True)
    phone: Mapped[str] = mapped_column(nullable=True)
    checkins_enabled: Mapped[bool] = mapped_column(server_default="true", default=True, nullable=False)
    calendar_sync_enabled: Mapped[bool] = mapped_column(server_default="true", default=True, nullable=False)
    personal_memory_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    ai_processing_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", default=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    #SQLEnum(UserTier, name="user_tier")Tells the database: "Create a custom rule in PostgreSQL named user_tier. If anyone tries to insert a value that isn't 'free' or 'premium', block it and throw an error
    tier: Mapped[UserTier] = mapped_column(SQLEnum(UserTier, name="user_tier"), server_default=UserTier.free.value, default=UserTier.free, nullable=False)
    # remove email and password_hash entirely — Supabase Auth owns these now
    country_code: Mapped[str | None] = mapped_column(String(2), nullable=True)
    first_name: Mapped[str | None] = mapped_column(String, nullable=True)
    current_streak: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    longest_streak: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_active_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_active_timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)


class DeletedUserIdentity(Base):
    __tablename__ = "deleted_user_identities"

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
