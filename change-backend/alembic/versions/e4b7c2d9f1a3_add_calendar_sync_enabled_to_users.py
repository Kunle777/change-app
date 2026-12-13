"""add calendar_sync_enabled to users

Revision ID: e4b7c2d9f1a3
Revises: d9e8f7a6b5c4
Create Date: 2026-12-13

Master account-level calendar-sync switch. Existing and new users default
to true, preserving current per-task sync behaviour; per-task flags stay
independent. RLS is row-level and unaffected by the new column.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e4b7c2d9f1a3'
down_revision: Union[str, Sequence[str], None] = 'd9e8f7a6b5c4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('users', sa.Column('calendar_sync_enabled', sa.Boolean(), server_default='true', nullable=False))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('users', 'calendar_sync_enabled')
