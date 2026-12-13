"""persist reliability state for deletion, event delivery and memory indexing

Revision ID: c6a9e3d1b742
Revises: f17a9d2c4b60
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "c6a9e3d1b742"
down_revision: Union[str, Sequence[str], None] = "f17a9d2c4b60"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "deleted_user_identities",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "deleted_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.execute("ALTER TABLE deleted_user_identities ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE deleted_user_identities FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY deleted_user_identities_owner_select "
        "ON deleted_user_identities FOR SELECT TO PUBLIC "
        "USING (user_id::text = NULLIF(current_setting('app.current_user_id', true), ''))"
    )
    op.execute(
        "CREATE POLICY deleted_user_identities_owner_insert "
        "ON deleted_user_identities FOR INSERT TO PUBLIC "
        "WITH CHECK (user_id::text = NULLIF(current_setting('app.current_user_id', true), ''))"
    )

    op.add_column(
        "task_event_outbox",
        sa.Column("last_attempted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_task_event_outbox_retry_order",
        "task_event_outbox",
        [
            sa.text("COALESCE(last_attempted_at, created_at)"),
            sa.text("created_at"),
        ],
    )

    op.create_table(
        "memory_index_attempts",
        sa.Column("source_type", sa.String(length=30), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "last_attempted_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="1", nullable=False),
        sa.Column("last_error", sa.String(length=100), nullable=True),
        sa.PrimaryKeyConstraint("source_type", "source_id"),
    )
    op.create_index(
        "ix_memory_index_attempts_user_source_retry",
        "memory_index_attempts",
        ["user_id", "source_type", "last_attempted_at"],
    )
    op.execute("ALTER TABLE memory_index_attempts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE memory_index_attempts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY memory_index_attempts_owner_access "
        "ON memory_index_attempts FOR ALL TO PUBLIC "
        "USING (user_id::text = NULLIF(current_setting('app.current_user_id', true), '')) "
        "WITH CHECK (user_id::text = NULLIF(current_setting('app.current_user_id', true), ''))"
    )
    op.execute(
        "CREATE POLICY memory_index_attempts_sweeper_access "
        "ON memory_index_attempts FOR ALL TO PUBLIC "
        "USING (current_setting('app.maintenance_job', true) = "
        "'app.memory.tasks.sweep_memory_index_job') "
        "WITH CHECK (current_setting('app.maintenance_job', true) = "
        "'app.memory.tasks.sweep_memory_index_job')"
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS memory_index_attempts_sweeper_access "
        "ON memory_index_attempts"
    )
    op.execute(
        "DROP POLICY IF EXISTS memory_index_attempts_owner_access "
        "ON memory_index_attempts"
    )
    op.drop_index(
        "ix_memory_index_attempts_user_source_retry",
        table_name="memory_index_attempts",
    )
    op.drop_table("memory_index_attempts")
    op.drop_index(
        "ix_task_event_outbox_retry_order", table_name="task_event_outbox"
    )
    op.drop_column("task_event_outbox", "last_attempted_at")
    op.execute(
        "DROP POLICY IF EXISTS deleted_user_identities_owner_insert "
        "ON deleted_user_identities"
    )
    op.execute(
        "DROP POLICY IF EXISTS deleted_user_identities_owner_select "
        "ON deleted_user_identities"
    )
    op.drop_table("deleted_user_identities")
