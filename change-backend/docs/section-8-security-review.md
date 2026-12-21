# ELVYN — §8 Security and Isolation Review

- Date: 2026-12-20. Scope: read-only review only — no credential, role,
  policy, data, migration, config, or deployment change was made.
- Method: the Dec 13 assessment, Stage 2A live verification, switch
  verification, and runtime smoke docs in this folder, plus current code
  inspection and one read-only live check today (information_schema column
  lists + current_user via the app's own engine; no user data read, no
  RLS context set, nothing modified, no secrets printed).
- Prior docs referenced: `restricted-runtime-role-assessment.md` (Dec 13),
  `stage-2a-live-verification.md` (Dec 13), `switch-verification-readonly.md`
  (Dec 13), `runtime-smoke-elvyn-app.md` (Dec 13).

## Verdict

The expected configuration is **runtime = `elvyn_app` (restricted,
NOBYPASSRLS) via `DATABASE_URL`, migrations = owner via `SUPABASE_DB_URL`**.
The local checkout matches it: today's read-only connection authenticated
as `elvyn_app`. One documentation discrepancy remains (below), and the
production environment's actual `DATABASE_URL` user is unverified from the
repository — the operator must confirm it.

## 1. Which role the API runtime is expected to use

`elvyn_app`. The Dec 13 cutover verified it end to end: pooler auth as
`elvyn_app.<project-ref>` (switch item 1), least-privilege attributes
(switch item 3), SELECT compatibility with RLS binding on all 16 tables
(switch item 4), pgvector resolution (switch item 5), and an API + worker +
Beat smoke run on the switched URL (smoke items 1–3, 5–8). The local
`.env` still holds the restricted credentials today (verified by
connecting: `current_user = elvyn_app`).

## 2. Which role migrations use

The owner account via `SUPABASE_DB_URL`, exclusively. `alembic/env.py`
resolves its URL from `get_migration_url()` only, `get_database_url()` is
never a fallback, and `tests/test_db_urls.py` pins the separation. No
change needed.

## 3. Whether the runtime role has BYPASSRLS

No. Live `pg_roles` on Dec 13 showed `elvyn_app` with
`rolsuper/rolbypassrls/rolcreatedb/rolcreaterole = false`, `rolcanlogin =
true`. Today's session re-observed unprivileged behavior consistent with
that (the role cannot read `alembic_version`: `InsufficientPrivilege`).
Consequence for tooling: runtime code must never depend on reading
`alembic_version` — the startup schema guard (`app/schema_guard.py`) uses
column probes instead for exactly this reason.

I do **not** claim RLS enforces isolation in production: enforcement holds
only where `DATABASE_URL` actually resolves to `elvyn_app` (see §7).

## 4. Whether task, pending-action, and memory queries are user-scoped

Yes, in two independent layers:

- Application level: every service filters by the caller id; tasks
  double-scope through opaque references (`resolve_task_reference`);
  pending-action reads/writes carry `user_id` predicates plus
  `SELECT ... FOR UPDATE`.
- RLS level: 16/16 tables ENABLED + FORCED with fail-closed owner policies
  on transaction-local `app.current_user_id`, zero drift live on Dec 13.
  Today's migration (`a7e4c1d9f306`) adds columns only — no new table, so
  no new policy is required. Standing rule for future work: any migration
  that creates a table must add ENABLE + FORCE + owner policies in the
  same migration.

## 5. Whether any background worker requires privileged access

No. Celery database jobs run either per-owner (server-enqueued owner id,
UUID-validated) or under one of the 4 allowlisted maintenance contexts
(`maintenance_db_session`, test-pinned equal to the SQL allowlist). Beat
publishes to Redis only and never touches the database; the legacy
`check_reminders` task performs no DB I/O. No worker needs superuser,
BYPASSRLS, DDL, or cross-user reads.

## 6. Whether RLS context is correctly applied

Yes. Identity flows JWT → `decode_supabase_token` → `set_request_user`
(`SET LOCAL app.current_user_id`) before any user-table access on all
request surfaces, AI branch/summary sessions, and the per-owner Celery
path. `RLSAwareSession` re-stamps after commit/rollback; savepoint
rollback cannot clear the request stamp; the pooler `''` quirk denies via
`NULLIF`. No code path assumes bypass (no DDL/TRUNCATE/GRANT/SET ROLE,
no `auth.*`/`storage.*` reads, no unhooked session entry points).

One gap is still open from the smoke test (item 4): an authenticated
end-to-end read as a real user (sign in, read own tasks, confirm
cross-user 404s) was never exercised because no test account exists.
Recommend it during the next production verification window.

## 7. Discrepancy and safest correction

Discrepancy: `docs/production-deployment.md` §"Current runtime-role
limitation" still states `DATABASE_URL` resolves to `postgres` with
`BYPASSRLS=true`. That contradicts the Dec 13 cutover evidence (local
`.env` holds `elvyn_app` credentials, verified then and again today).
Either the note is stale, or production was never switched while local
was. The repository cannot distinguish these — hosting env is not in the
repo — so do not assume.

Safest correction, in order (operator actions; nothing here was executed):

1. Read the production `DATABASE_URL` user (host console only; never paste
   the URL anywhere). Expect `elvyn_app.<project-ref>`.
2. If production still resolves to `postgres`, isolation there is
   application-level only. Switch per the Dec 13 runbook (switch item 10
   + Stage 2A §4 password procedure + §7 deployment order), then soak:
   chat, tasks, memory, deletion, Celery sweep/outbox, error rates, p95.
3. Update the `production-deployment.md` limitation note to the verified
   state with a date, whichever it is.
4. Carried low-risk items (unchanged): the missing `users → auth.users`
   FK decision (re-add vs codify removal), `REVOKE` parity for
   `purge_memory_chunks_when_memory_disabled()`, optional `REVOKE UPDATE,
   DELETE ON deleted_user_identities FROM elvyn_app`.

## 8. Ownership and security regression tests (brief item 38)

`tests/test_mvp_isolation.py`, `tests/test_rls_context.py`, and
`tests/test_db_urls.py` were run in this pass (see final report for the
result). The `postgres_integration` suites remain deselected by default
per `pytest.ini`; they need a disposable PG17+pgvector database with the
`auth.users` stub fixture (assessment §8.3) and were not run here.
