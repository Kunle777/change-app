"""add calendar_sync to tasks and task_series

Revision ID: d9e8f7a6b5c4
Revises: bad3ba06abc1
Create Date: 2026-12-13

Stores the user's device-calendar sync intent server-side so it survives
reinstalls, reconciles across devices, and drives occurrence sync for
recurring series. Existing rows default to false; local events created
before this flag stay untouched client-side unless their task is
verifiably deleted, completed, or cancelled. RLS is row-level and
unaffected by new columns.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd9e8f7a6b5c4'
down_revision: Union[str, Sequence[str], None] = 'bad3ba06abc1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('tasks', sa.Column('calendar_sync', sa.Boolean(), server_default='false', nullable=False))
    op.add_column('task_series', sa.Column('calendar_sync', sa.Boolean(), server_default='false', nullable=False))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('task_series', 'calendar_sync')
    op.drop_column('tasks', 'calendar_sync')
