"""merge production 9f3c and local 2bc3 migration branches

Revision ID: 940c8deb1275
Revises: 9f3c2b7a41de, 2bc3a4d67e95

Reconciliation node. Production history continued b318d2f7c641 with
9f3c2b7a41de (personal-memory purge triggers; file reconstructed from
live observation) while local development continued it with
94c83df7bae6 (AI-processing consent column) and then 2bc3a4d67e95 (RLS
policies). This merge joins the production branch with the TIP of the
local branch (2bc3, not 94c83: joining 94c83 would leave 2bc3 dangling
as a second head, which was verified and rejected). It carries no
schema changes of its own, so the production upgrade path runs the
local branch in order (94c83, then 2bc3) before landing on this merge.

Downgrade note: this node performs no schema operations, so downgrading
through it undoes nothing by itself. Name the target branch explicitly,
e.g. `alembic downgrade 940c8deb1275:2bc3a4d67e95`. Downgrading further
runs real downgrades: toward 2bc3 reverts the RLS policies, and toward
b318 via 94c83 would DROP the ai_processing_enabled column and destroy
consent data - snapshot first, and never downgrade through the
9f3c2b7a41de baseline on a live database (its own downgrade refuses).
"""

revision = "940c8deb1275"
down_revision = ("9f3c2b7a41de", "2bc3a4d67e95")
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Graph node only: both parents' schema changes already applied.
    pass


def downgrade() -> None:
    # Nothing to undo at this node. See the docstring before downgrading
    # toward either parent branch.
    pass
