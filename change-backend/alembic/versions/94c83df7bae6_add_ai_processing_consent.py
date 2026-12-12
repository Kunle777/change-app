"""add users.ai_processing_enabled (explicit AI-processing consent, default off)

Revision ID: 94c83df7bae6
Revises: b318d2f7c641
"""

from alembic import op
import sqlalchemy as sa


revision = "94c83df7bae6"
down_revision = "b318d2f7c641"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("ai_processing_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("users", "ai_processing_enabled")
