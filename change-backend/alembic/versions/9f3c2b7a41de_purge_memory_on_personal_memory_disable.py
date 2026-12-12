"""reconstructed: purge derived memory when personal memory is disabled

Revision ID: 9f3c2b7a41de
Revises: b318d2f7c641

RECONSTRUCTED BASELINE - READ BEFORE MODIFYING.

The original file for this revision is missing from Git and GitHub
(searched all refs, reflogs, tags, stashes, unreachable objects, remote
refs, and dangling blobs). Its contents below reproduce objects verified
against the live Supabase database via read-only inspection
(pg_get_functiondef, information_schema.triggers): the purge function and
its two users triggers, with the observed SECURITY DEFINER property,
search_path, conditions, and timing.

Parent uncertainty: b318d2f7c641 is the evidence-based parent (production
contains f921/b318 objects and carries this stamp as a single linear
head). The original down_revision cannot be proven without the original
file; do not treat this ancestry as historical certainty.

Row-level trigger form (FOR EACH ROW, no WHEN clause) is inferred: the
function body references NEW, which is only valid in row-level triggers,
matching the sibling purge triggers in 7c9d1a4e6f20. The condition lives
in the function body, so behavior is identical with or without a WHEN
clause.

Downgrade is intentionally irreversible (see below): dropping these
objects would remove live privacy behavior.
"""

from alembic import op


revision = "9f3c2b7a41de"
down_revision = "b318d2f7c641"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.purge_memory_chunks_when_memory_disabled()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path TO 'pg_catalog', 'public'
        AS $function$
        BEGIN
            IF NEW.personal_memory_enabled IS FALSE THEN
                DELETE FROM public.memory_chunks WHERE user_id = NEW.id;
            END IF;
            RETURN NEW;
        END;
        $function$
        """
    )
    op.execute(
        "DROP TRIGGER IF EXISTS users_purge_memory_on_memory_disable ON users"
    )
    op.execute(
        """
        CREATE TRIGGER users_purge_memory_on_memory_disable
        AFTER UPDATE ON users
        FOR EACH ROW
        EXECUTE FUNCTION public.purge_memory_chunks_when_memory_disabled()
        """
    )
    op.execute("DROP TRIGGER IF EXISTS users_purge_memory_on_insert ON users")
    op.execute(
        """
        CREATE TRIGGER users_purge_memory_on_insert
        AFTER INSERT ON users
        FOR EACH ROW
        EXECUTE FUNCTION public.purge_memory_chunks_when_memory_disabled()
        """
    )


def downgrade() -> None:
    raise RuntimeError(
        "Irreversible baseline: downgrading 9f3c2b7a41de would drop the live "
        "personal-memory purge triggers and function. Restore from a database "
        "snapshot instead; never downgrade through this revision on a live database."
    )
