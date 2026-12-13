"""add per-conversation context summary state

Revision ID: f17a9d2c4b60
Revises: e4b7c2d9f1a3
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "f17a9d2c4b60"
down_revision: Union[str, Sequence[str], None] = "e4b7c2d9f1a3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "ai_conversations",
        sa.Column("context_summary", postgresql.JSONB(), nullable=True),
    )
    op.add_column(
        "ai_conversations",
        sa.Column(
            "context_summary_through_interaction_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
    )
    op.add_column(
        "ai_conversations",
        sa.Column(
            "context_summary_version",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        "ai_conversations",
        sa.Column("context_summary_updated_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("ai_conversations", "context_summary_updated_at")
    op.drop_column("ai_conversations", "context_summary_version")
    op.drop_column("ai_conversations", "context_summary_through_interaction_id")
    op.drop_column("ai_conversations", "context_summary")
