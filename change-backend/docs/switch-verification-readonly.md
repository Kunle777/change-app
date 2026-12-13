# ELVYN — Restricted Connection Verification (Read-Only)

- Date: 2026-12-13. Scope: verify-only; no switch authorized or performed.
- Method: redacted config parse (user/host/port/db only, passwords never
  read or printed), code inspection, and Stage 2A live evidence (cited, not
  re-run). No file, credential, database object, or service was changed; no
  Gemini quota used; no data created or modified.

## Gate result (re-run after switch)

`DATABASE_URL` now holds the **new restricted credentials**
(`elvyn_app.<project-ref>`, `postgresql+asyncpg://`, same pooler host/port/db);
`SUPABASE_DB_URL` is unchanged (owner, `postgresql://` driver). Gate passed;
section B executed read-only (read-only session, rolled-back transactions,
SELECTs only, no RLS context ever set, no quota used, nothing modified).

## D. Report

1. **Connection authentication: PASS.** Pooler session-mode connection as
   `elvyn_app.<project-ref>` authenticated first try. No password was
   printed, logged, or stored anywhere by this exercise.
2. **Actual database user and database name: PASS.** `current_user =
   elvyn_app`, `current_database() = postgres`, server 17.11.
3. **Restricted role attributes: PASS.** `rolsuper/rolbypassrls/rolcreatedb/
   rolcreaterole = false`, `rolcanlogin = true` — exactly the
   least-privilege shape.
4. **Table SELECT compatibility: PASS.** `SELECT count(*)` succeeded on all
   16 application tables, each returning 0 rows with no RLS context set.
   This proves both halves at once: the table privilege works (no
   permission error) and RLS binds the role (fail-closed, no bypass).
5. **pgvector compatibility: PASS.** `search_path` resolves to
   `public, extensions` through the pooler; literal `'[1,0,0]'::vector <=>
   '[0,1,0]'::vector` returned `1.0`; `gen_random_uuid()` works. No table
   touched, no quota used.
6. **RLS context compatibility: VERIFIED BY CODE REVIEW.**
   - Identity stamping (`SET LOCAL app.current_user_id`) happens before any
     user-table access on all request surfaces (`get_current_user`,
     `ensure_my_profile`, `delete_my_account`), AI branch/summary sessions,
     and the per-owner Celery indexing job; the 4 DB maintenance jobs use
     allowlisted `maintenance_db_session` contexts.
   - No code path assumes RLS bypass: no DDL/TRUNCATE/GRANT/SET ROLE in app
     code; no reads from `auth.*`/`storage.*`; no alternate engines or raw
     drivers (only the `DATABASE_URL` async engine and the Celery `NullPool`
     factory); no unhooked session entry points; health probes execute only
     `select(1)` and are auth-gated.
7. **Celery/Beat compatibility: VERIFIED BY CODE REVIEW.** Workers build
   sessions from `DATABASE_URL` (`celery_database.py`); Beat publishes the
   4 maintenance jobs to Redis only and never touches the database; broker
   and result backend are Redis (Upstash TLS-aware). The legacy
   `check_reminders` task performs no DB I/O.
8. **Alembic owner-connection separation: VERIFIED.** `alembic/env.py` uses
   `SUPABASE_DB_URL` exclusively; the runtime engine uses `DATABASE_URL`
   exclusively; `get_migration_url` has no runtime call sites and
   `test_db_urls.py` pins the no-fallback behavior. (Cosmetic: `database.py`
   imports `get_migration_url` without using it.)
9. **Blockers before switching: NONE.** All of A, B, and C pass.
   Remaining non-blocking notes (carried from Stage 2A): the `elvyn_app`
   password now in use should be the freshly set one per the approved
   procedure; decide the missing `users → auth.users` FK (re-add vs codify
   removal) separately; optional `REVOKE UPDATE, DELETE` tightening on
   `deleted_user_identities`.
10. **Recommendation: READY TO SWITCH** — every verification item passes.
    Suggested next step (outside this read-only exercise): start API/worker
    on the switched connection and soak (chat, tasks, memory, deletion,
    Celery sweep/outbox), watching error rates and p95.

---

This exercise changed nothing: no edits, migrations, commits, or deploys;
no quota used; no data created or modified. The `DATABASE_URL` switch itself
was performed by the operator before the re-run.
