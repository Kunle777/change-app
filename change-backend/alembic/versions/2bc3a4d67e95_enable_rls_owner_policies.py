"""enable row-level security with owner and maintenance policies

Revision ID: 2bc3a4d67e95
Revises: 94c83df7bae6

Every user-owned table gets:
- ENABLE + FORCE ROW LEVEL SECURITY. FORCE binds table-owner roles too;
  without it an owner-role application connection would bypass RLS
  entirely. Superuser and BYPASSRLS roles still bypass by design.
- <table>_owner_access: the acting user only sees and writes rows whose
  owner column matches transaction-local app.current_user_id. A missing
  or invalid setting fails closed (NULL comparison matches nothing).
  WITH CHECK on the same expression blocks cross-user INSERTs and
  ownership reassignment through UPDATE.
- <table>_maintenance_access: the five scheduled cross-user jobs,
  allowlisted by exact Celery task name in app.maintenance_job.

Application code sets both settings transaction-locally (SET LOCAL via
app.db_context), so nothing leaks across pooled checkouts. RLSAwareSession
re-asserts context after commit/rollback for flows that keep working in
one session (refresh-after-commit, sweeps).
"""

from alembic import op

revision = "2bc3a4d67e95"
down_revision = "94c83df7bae6"
branch_labels = None
depends_on = None

# (table, owner column)
USER_TABLES = (
    ("users", "id"),
    ("feature_entitlements", "user_id"),
    ("tasks", "user_id"),
    ("task_series", "user_id"),
    ("task_events", "user_id"),
    ("task_event_outbox", "user_id"),
    ("brain_dumps", "user_id"),
    ("checkins", "user_id"),
    ("memory_chunks", "user_id"),
    ("ai_conversations", "user_id"),
    ("ai_interactions", "user_id"),
    ("pending_actions", "user_id"),
    ("ai_usage_logs", "user_id"),
    ("wins", "user_id"),
)

MAINTENANCE_JOBS = (
    "app.tasks_celery.check_reminders",
    "app.tasks_celery.spawn_recurring_task_job",
    "app.tasks_celery.record_overdue_task_events_job",
    "app.tasks_celery.deliver_task_event_outbox_job",
    "app.memory.tasks.sweep_memory_index_job",
)


def _maintenance_list() -> str:
    return ", ".join(f"'{name}'" for name in MAINTENANCE_JOBS)


def upgrade() -> None:
    for table, column in USER_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS {table}_owner_access ON {table}")
        op.execute(
            f"CREATE POLICY {table}_owner_access ON {table} FOR ALL TO PUBLIC "
            f"USING ({column} = current_setting('app.current_user_id', true)::uuid) "
            f"WITH CHECK ({column} = current_setting('app.current_user_id', true)::uuid)"
        )
        op.execute(f"DROP POLICY IF EXISTS {table}_maintenance_access ON {table}")
        op.execute(
            f"CREATE POLICY {table}_maintenance_access ON {table} FOR ALL TO PUBLIC "
            f"USING (current_setting('app.maintenance_job', true) IN ({_maintenance_list()})) "
            f"WITH CHECK (current_setting('app.maintenance_job', true) IN ({_maintenance_list()}))"
        )


def downgrade() -> None:
    for table, _column in USER_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {table}_owner_access ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_maintenance_access ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    # memory_chunks already had RLS enabled before this migration.
    op.execute("ALTER TABLE memory_chunks ENABLE ROW LEVEL SECURITY")
