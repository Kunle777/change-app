"""index brain_dumps by owner

Revision ID: 5c46d521a820
Revises: c6a9e3d1b742
Create Date: 2026-12-13

Every Brain Dump access path filters on user_id (list, detail, update,
delete), but brain_dumps is the only user-owned table without a user_id
index: pg_stat showed 779 sequential scans against 2 index scans, and
EXPLAIN plans a Seq Scan + Sort for the list query. A plain btree on
user_id matches the ix_tasks_user_id / ix_checkins_user_id convention
and the BrainDump model metadata. Plain (non-concurrent) creation is
safe: the table holds dozens of rows, so the build takes milliseconds
and CONCURRENTLY would require restructuring env.py's transactional
migrations for no benefit. No partial predicate: the access path has
no soft-delete or status filter. Reversible via DROP INDEX.
"""

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '5c46d521a820'
down_revision: Union[str, Sequence[str], None] = 'c6a9e3d1b742'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index(
        op.f('ix_brain_dumps_user_id'), 'brain_dumps', ['user_id'], unique=False
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_brain_dumps_user_id'), table_name='brain_dumps')
