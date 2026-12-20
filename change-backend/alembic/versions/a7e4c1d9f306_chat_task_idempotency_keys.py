"""chat + task idempotency keys for duplicate-submission protection

Revision ID: a7e4c1d9f306
Revises: 5c46d521a820

Two additive, backward-compatible columns (both nullable; no backfill):

- pending_actions.action_fingerprint: stable identity of a staged logical
  action (tool + normalized arguments, excluding snapshots). The partial
  unique index lets a repeated submission of the same open proposal reuse
  the existing pending row instead of staging a duplicate; resolved or
  expired proposals never collide, so genuinely repeated tasks still work.
- tasks.client_request_key: caller-supplied idempotency key for POST
  /api/tasks. Retries of one submission carry the same key and return the
  original row; new submissions omit it or use a fresh key.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "a7e4c1d9f306"
down_revision: Union[str, Sequence[str], None] = "5c46d521a820"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "pending_actions",
        sa.Column("action_fingerprint", sa.String(length=64), nullable=True),
    )
    op.create_index(
        "uq_pending_actions_open_fingerprint",
        "pending_actions",
        ["user_id", "conversation_id", "action_fingerprint"],
        unique=True,
        postgresql_where=sa.text(
            "status = 'pending' AND action_fingerprint IS NOT NULL"
        ),
    )
    op.add_column(
        "tasks",
        sa.Column("client_request_key", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_index(
        "uq_tasks_user_client_key",
        "tasks",
        ["user_id", "client_request_key"],
        unique=True,
        postgresql_where=sa.text("client_request_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_tasks_user_client_key", table_name="tasks")
    op.drop_column("tasks", "client_request_key")
    op.drop_index("uq_pending_actions_open_fingerprint", table_name="pending_actions")
    op.drop_column("pending_actions", "action_fingerprint")
