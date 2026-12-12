"""fail-closed owner policies without uuid cast

Revision ID: bad3ba06abc1
Revises: 940c8deb1275

Corrects the owner policies created in 2bc3a4d67e95. Those policies
compare the owner column with
``current_setting('app.current_user_id', true)::uuid``. The cast raises
``invalid input syntax for type uuid: ""`` whenever the setting holds an
empty string, instead of failing closed as that migration documents.

An empty string demonstrably occurs on the Supabase pooler: after a
transaction that ran SET LOCAL on app.current_user_id ends, the pooled
backend keeps reporting the setting as '' (verified live: fresh NULL,
in-transaction UUID, post-rollback '') until the backend is recycled.
Every context-less query on such a backend then errors instead of
denying, which also breaks maintenance-context writes because policy
OR-branches do not short-circuit the cast error.

The corrected expression compares as text and maps '' to NULL, so every
non-UUID state (NULL, '', garbage) denies without erroring:

    <column>::text = NULLIF(current_setting('app.current_user_id', true), '')

For canonical lowercase UUIDs (the only form the application sets, via
str(uuid.UUID)) text equality matches exactly the rows the cast
comparison matched. Non-canonical spellings (e.g. uppercase) now deny
instead of matching; no application path produces them, and denial is
the fail-closed direction.

Maintenance policies are unchanged: they contain no cast and already
fail closed on ''.
"""

from alembic import op

revision = "bad3ba06abc1"
down_revision = "940c8deb1275"
branch_labels = None
depends_on = None

# (table, owner column) — same coverage as 2bc3a4d67e95.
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

OLD_OWNER_USING = "{column} = current_setting('app.current_user_id', true)::uuid"


def _new_expression(column: str) -> str:
    return (
        f"{column}::text = "
        "NULLIF(current_setting('app.current_user_id', true), '')"
    )


def upgrade() -> None:
    for table, column in USER_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {table}_owner_access ON {table}")
        op.execute(
            f"CREATE POLICY {table}_owner_access ON {table} FOR ALL TO PUBLIC "
            f"USING ({_new_expression(column)}) "
            f"WITH CHECK ({_new_expression(column)})"
        )


def downgrade() -> None:
    for table, column in USER_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {table}_owner_access ON {table}")
        op.execute(
            f"CREATE POLICY {table}_owner_access ON {table} FOR ALL TO PUBLIC "
            f"USING ({OLD_OWNER_USING.format(column=column)}) "
            f"WITH CHECK ({OLD_OWNER_USING.format(column=column)})"
        )
    # Downgrading re-exposes the pooler empty-string error behavior
    # described above; prefer rolling forward instead.
