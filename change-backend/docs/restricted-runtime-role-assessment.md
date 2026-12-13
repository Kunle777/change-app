# ELVYN — Restricted PostgreSQL Runtime Role: Security Assessment and Migration Plan

- Date: 2026-12-13
- Scope: Stages 1–4 only (read-only inspection, design, test mapping, report).
- Method: inspection of backend code, Alembic migrations, tests, and docs, plus
  local runs of the database-independent test suite. **No SQL was executed
  against the live database, no roles or credentials were changed, and nothing
  was committed, pushed, deployed, or built.** All live-database attributes are
  marked LIVE-PENDING until read-only inspection is explicitly approved.
- No secret values are printed in this report.

## Headline verdict

**The restricted role is compatible with the current implementation. No blocking
code changes are required.** The per-user RLS design is already fully
implemented in code and migrations; the cutover is role + grants + `DATABASE_URL`
swap. Three items must be verified live after approval (custom-role pooler
auth, `extensions`-schema visibility, `PUBLIC` execute on helper functions),
and three integration-test gaps must be closed (malformed context, savepoint
rollback, full run under the restricted role).

The single most important finding: **RLS policies exist and are correct, but
the current runtime role bypasses them entirely.** `DATABASE_URL` resolves to
the `postgres` superuser role (`BYPASSRLS=true`), which skips even `FORCE`D
row-level security. Effective isolation today comes only from the
application-level ownership checks (which are comprehensive — see §4). The
restricted role turns the already-written policies from documentation into
enforcement.

## 1. Current security architecture and verified findings

Two-URL design (`app/db_config.py`, pinned by `tests/test_db_urls.py`):

| Connection | Env var | Purpose | Current role (repo-verified) |
|---|---|---|---|
| Runtime (API + Celery) | `DATABASE_URL` | All request/job queries via SQLAlchemy | `postgres`, `BYPASSRLS=true` |
| Migrations only | `SUPABASE_DB_URL` | Alembic upgrades (`alembic/env.py`) | Owner account (same or dedicated; doc notes same account today) |

Source: `docs/production-deployment.md` §"Current runtime-role limitation"
states both facts explicitly. Live `pg_roles` confirmation is LIVE-PENDING.

Key verified findings (V = verified from repo, LP = live-pending):

1. (V) RLS is ENABLED + FORCED on all 16 application tables, with fail-closed
   owner policies keyed on transaction-local `app.current_user_id` and a
   5-job maintenance allowlist keyed on `app.maintenance_job`.
2. (V) No migration contains `GRANT`, `CREATE ROLE`, or default-privilege
   statements, so the runtime works today only through superuser privilege.
3. (V) Identity never uses `auth.uid()` or JWT claims inside PostgreSQL; the
   backend never forwards the Supabase JWT (`app/db_context.py` docstring).
4. (V) All 56 route handlers that take `Depends(get_db)` carry authentication
   (`get_current_user` or direct verified-JWT decode + stamping); audit script
   output kept in this assessment's working notes. The only unstamped database
   use is auth-gated health probes (`/health/db`, `/health/ready` 401 without
   a token — pinned by `tests/test_config_security.py`) and the DB-less
   `/health` liveness probe.
5. (V) Every state-changing path stamps identity before touching user tables,
   including signup repair (`ensure_my_profile`), account deletion,
   concurrent AI read branches, post-response summary jobs, per-owner Celery
   indexing, and the four DB-touching maintenance jobs.
6. (V) The Supabase pooler keeps reporting `app.current_user_id` as `''`
   (not NULL) on recycled backends after a stamped transaction ends; the
   policies map `''` to NULL and deny (`bad3ba06abc1` docstring, recorded as
   live-verified by a prior session — secondhand, see assumptions).
7. (LP) `pg_roles` attributes, live `pg_policies` contents, live object
   ownership, live default privileges, and live `search_path`/`USAGE` on the
   `extensions` schema were NOT queried (approval boundary).

## 2. RLS policy inventory and dependencies

### 2.1 Table coverage (16/16 application tables)

14 tables via `2bc3a4d67e95` (ENABLE + FORCE + 2 policies each), owner
expression corrected to fail-closed text comparison via `bad3ba06abc1`:

`users` (`id`), `feature_entitlements`, `tasks`, `task_series`,
`task_events`, `task_event_outbox`, `brain_dumps`, `checkins`,
`memory_chunks`, `ai_conversations`, `ai_interactions`, `pending_actions`,
`ai_usage_logs`, `wins` (all `user_id` except `users.id`).

Plus 2 tables via `c6a9e3d1b742` (ENABLE + FORCE):

| Table | Policies | Notes |
|---|---|---|
| `deleted_user_identities` | `*_owner_select` (SELECT), `*_owner_insert` (INSERT) | No UPDATE/DELETE/maintenance policy: tombstones are append-only by design |
| `memory_index_attempts` | `*_owner_access` (ALL), `*_sweeper_access` (maintenance job `sweep_memory_index_job` only) | Narrowest maintenance scope in the schema |

Canonical policy shape (owner):

```sql
CREATE POLICY <table>_owner_access ON <table> FOR ALL TO PUBLIC
USING (<column>::text = NULLIF(current_setting('app.current_user_id', true), ''))
WITH CHECK (<column>::text = NULLIF(current_setting('app.current_user_id', true), ''));
```

Maintenance shape: `USING/WITH CHECK
(current_setting('app.maintenance_job', true) IN (<5 exact Celery task names>))`.
The SQL allowlist is test-pinned equal to `MAINTENANCE_JOBS` in
`app/db_context.py` (`test_rls_context.py::test_maintenance_allowlist_matches_app_constant`).

Non-NULL states deny without erroring: NULL, `''`, and garbage all fail the
text comparison. Non-canonical UUID spellings (e.g. uppercase) deny rather
than match — fail-closed direction, no application path produces them.

Out of scope (correctly): `alembic_version` (migration bookkeeping; the
runtime never reads it) and dropped legacy financial tables
(`c814f9a1d70e`). The `users.id → auth.users.id ON DELETE CASCADE` foreign
key needs no grant (FK enforcement bypasses RLS and needs no privilege on
the referenced table).

### 2.2 Trigger functions

| Function | `SECURITY DEFINER` | `search_path` | `REVOKE FROM PUBLIC` | Self-scoping |
|---|---|---|---|---|
| `touch_memory_source_updated_at()` | No (runs as caller) | `pg_catalog, public` | n/a | Only sets `NEW.updated_at` |
| `invalidate_memory_source_chunks()` | Yes | `pg_catalog, public` | Yes | Deletes `memory_chunks` for `OLD/NEW.user_id` + source only |
| `purge_memory_chunks_when_ai_disabled()` | Yes | `pg_catalog, public` | Yes | Deletes `memory_chunks` for `NEW.user_id` |
| `purge_memory_chunks_when_memory_disabled()` | Yes | `pg_catalog, public` | **Missing** | Deletes `memory_chunks` for `NEW.id` |

Gap (low risk, fix proposed in §7): the fourth function lacks the
`REVOKE ALL ON FUNCTION ... FROM PUBLIC` its siblings have. Direct invocation
outside a trigger context is harmless (the `NEW`-guarded body does nothing),
but the inconsistency should be closed for uniformity. Trigger firing does
not require `EXECUTE`, so adding the `REVOKE` cannot break the triggers.

### 2.3 External dependencies the policies and queries rely on

- `set_config` / `current_setting` with custom `app.*` GUCs: settable by any
  role, no grant needed.
- `pg_advisory_xact_lock` (idempotency + identity-lifecycle locks): no grant
  needed; xact-scoped, dies at commit.
- `gen_random_uuid()` server defaults (some tables) and pgvector `Vector` /
  `<=>` operator (`extensions` schema): EXECUTE defaults to `PUBLIC` and
  USAGE is presumed, but a fresh role's `search_path` (`"$user", public`)
  may not resolve the `extensions` schema. **Must verify live**; the design
  sets it explicitly (§7).
- No runtime DDL, `LISTEN`/`NOTIFY`, `COPY`, dblink, or `auth.*` reads exist in
  application code (verified by search).

## 3. Role/grant inventory (repo-verified; live confirmation pending)

| Item | State in repo | Evidence |
|---|---|---|
| Runtime role | `postgres` superuser, `BYPASSRLS=true` | `docs/production-deployment.md` limitation note |
| Migration role | Owner account via `SUPABASE_DB_URL`, never falls back to runtime URL | `app/db_config.py`, `alembic/env.py`, `test_db_urls.py` |
| Table/sequence/function GRANTs | None exist | No `GRANT`/`CREATE ROLE`/default-privilege statement in any of the 53 migration files |
| Function EXECUTEs revoked | 2 of 3 `SECURITY DEFINER` trigger functions | `7c9d1a4e6f20`; gap in `9f3c2b7a41de` (§2.2) |
| Table ownership | Migration role (inferred `postgres`) | All DDL runs through the owner URL; no ownership transfers |
| Sequences | None used (UUID PKs, client-side `uuid4`) | All models |
| Schemas touched by runtime | `public` (+ `extensions` for vector ops, `pg_catalog` builtins) | Models, raw SQL, `5a1c7e9b3d20` (`CREATE EXTENSION ... WITH SCHEMA extensions`) |

LIVE-PENDING (exact read-only checks to run after approval — not run):

```sql
SELECT rolname, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole, rolinherit, rolcanlogin
FROM pg_roles WHERE rolname IN ('postgres', '<runtime-user-from-DATABASE_URL>');
SELECT tablename, rowsecurity, forcerowsecurity FROM pg_tables
WHERE schemaname = 'public' ORDER BY 1;
SELECT schemaname, tablename, policyname, cmd, roles, qual, with_check
FROM pg_policies WHERE schemaname = 'public' ORDER BY 1, 2, 3;
SELECT n.nspname, c.relname, c.relowner::regrole, c.relkind
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname IN ('public', 'extensions') AND c.relkind IN ('r','v','m','f','S');
SELECT p.proname, p.prosecdef, p.proconfig, p.proowner::regrole
FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = 'public' AND p.prosecdef;
SELECT * FROM information_schema.role_table_grants WHERE grantee NOT IN ('postgres');
SELECT defaclrole::regrole, defaclnamespace::regnamespace, defaclobjtype, defaclacl
FROM pg_default_acl;
```

## 4. How user identity reaches PostgreSQL

No JWT claim or `auth.uid()` is visible to PostgreSQL. The single mechanism is
transaction-local GUC stamping performed by the backend after verifying the
Supabase JWT itself:

```text
client Bearer token
  -> HTTPBearer -> decode_supabase_token (ES256 via JWKS or HS256 via secret,
     pinned alg allowlist, audience "authenticated", expiry enforced)
  -> sub -> uuid.UUID (invalid -> 401, never reaches the DB)
  -> set_request_user(db, uuid): SELECT set_config('app.current_user_id', ..., true)
  -> every statement in the transaction is evaluated against owner policies
```

Per-surface stamping (all verified in code):

| Surface | Session | Stamp | Identity source |
|---|---|---|---|
| 53 standard routes | `get_db`, stamped inside `get_current_user` before any user-table read (ordering test-pinned) | user | Verified JWT `sub` |
| `POST /users/ensure`, `DELETE /auth/me` | `get_db` | user, first statement | Direct verified-JWT decode (same verifier) |
| AI read branches (`_gather_branches`) | Fresh `_branch_session` per branch | user | Verified `current_user.id`, never client input |
| Post-response summary (`BackgroundTasks`) | Fresh sessions in `_prepare/_commit_summary_batch` | user | Verified `current_user.id` captured in-route |
| Celery `index_memory_source_job` | Fresh engine, `NullPool` | per-owner user | Server-enqueued owner id, `uuid.UUID`-validated |
| 4 DB maintenance jobs | Fresh engine, `NullPool`, `maintenance_db_session` | named job (allowlisted) | Task name equality with SQL allowlist |
| `check_reminders` | None (no DB use) | — | — |
| `/health/db`, `/health/ready` | `get_db` | user (auth-gated) | Verified JWT |
| `/health`, docs placeholder | None / no DB | — | — |

Pooling and leakage analysis:

- API: SQLAlchemy `QueuePool` (3+1, recycle 300s, pre-ping off) over the
  Supabase pooler (transaction mode). Settings use `set_config(..., true)`
  = `SET LOCAL`: scoped to the current transaction, reset at
  COMMIT/ROLLBACK, so a checked-in connection carries no live identity.
- Known pooler quirk: recycled backends report the setting as `''` instead of
  NULL; policies `NULLIF` it to NULL and deny. Residual dependency: only `''`
  (never a stale UUID) has been observed; text comparison makes any
  non-canonical value deny.
- `RLSAwareSession` re-stamps lazily from a `ContextVar` after commit/rollback
  for flows that continue in one session. All current statement entry points
  (`execute`, `scalar(s)`, `refresh`, `flush`, `get`) call the restamp hook,
  and no code path uses unhooked entry points (`stream`, `connection`,
  `run_sync` — verified absent). Worst case of a future unhooked path is
  fail-closed denial, never a leak.
- `ContextVar`s are request/task-local; `asyncio` tasks inherit a copy at
  creation, so concurrent AI branches cannot cross-stamp (each branch also
  opens and stamps its own session). The one `loop.create_task` in the
  codebase only publishes to the Redis broker in a thread — no DB use.
- Nested transactions are savepoints only (`task_event_service`,
  `memory/retrieval`). PostgreSQL reverts only settings changed *after* a
  savepoint on rollback-to-savepoint, so the request stamp (set before any
  savepoint) survives; full rollback is covered by the restamp hook.
- Celery builds a fresh engine per task (`NullPool`, disposed after), so no
  connection — and no transaction state — is ever shared between jobs.

Application-level ownership checks are preserved throughout (every service
filters by caller id; tasks double-scope via opaque references) and are
unchanged by this plan — RLS becomes a second, independent enforcement layer.

## 5. Compatibility verdict

**Compatible. No blocking code, SQL-dependency, or architecture changes.**

| Requirement | Status |
|---|---|
| Policies apply to the new role | Yes — `TO PUBLIC`, non-owner non-bypass role cannot skip them; `FORCE` already set |
| Runtime privilege needs covered by grants | Yes — DML on 16 tables + schema USAGE only; no DDL, sequences, dblink, or cross-schema reads at runtime |
| Identity mechanism works without superuser | Yes — `set_config` on custom GUCs needs no privilege |
| Advisory locks, `now()`, casts | Yes — no privilege needed |
| Trigger functions under restricted caller | Yes — firing needs no `EXECUTE`; `SECURITY DEFINER` bodies run as owner and self-scope to the row's user |
| `users → auth.users` FK | Yes — FK enforcement needs no grant and bypasses RLS |

Must verify live after approval (each has a fallback in §7/§9):

1. The new login role can authenticate through the Supavisor pooler endpoint
   (else: direct connection; app-side pooling already exists).
2. `USAGE ON SCHEMA extensions` + `search_path` resolution of `vector`,
   `<=>`, and `gen_random_uuid()` for the new role (else: explicit
   `ALTER ROLE ... SET search_path` + `GRANT USAGE`, both in the proposal).
3. `PUBLIC` EXECUTE on `gen_random_uuid()` / vector operators as seen by a
   non-superuser (else: explicit `GRANT EXECUTE`).
4. Live `pg_policies` text matches the migration sources (drift check).

## 6. Required code, SQL, and configuration changes

### 6.1 Code: none required; two small additions recommended

1. Startup BYPASSRLS guard (recommended, cheap, default-suite testable): on
   engine init, `SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE
   rolname = CURRENT_USER` and refuse to boot the API/worker if true. This
   makes a future accidental swap back to an owner URL a loud startup failure
   instead of a silent loss of RLS. Test with a mocked result row.
2. Migration-coverage test (recommended): extend the existing
   `RLSMigrationDriftTests` pattern with a test that every `__tablename__` in
   `app/*/models.py` appears in the RLS migration table lists, so a future
   table cannot ship without policies. Purely static, no DB needed.

No service, router, session, pooling, or Celery changes are needed. The
`REVOKE` consistency fix for `purge_memory_chunks_when_memory_disabled()` is a
one-line SQL addition to a future migration, not application code.

### 6.2 SQL: role + grants (§7, proposal only — not executed)

Additive only: one new role, grants, default privileges for future tables,
one consistency `REVOKE`. No policy, table, data, or ownership changes.

### 6.3 Configuration

- `DATABASE_URL`: repoint from the owner account to the new restricted role
  (same database, same pooler endpoint if §5 item 1 verifies, else direct).
- `SUPABASE_DB_URL`: unchanged, still the owner account for Alembic.
- Nothing else changes: pool sizes, timeouts, Redis, Celery topology, and the
  frontend are untouched.

## 7. Proposed role grants and attributes (DO NOT RUN — pending approval)

```sql
-- 1. Least-privilege runtime role. LOGIN is required to connect; every other
--    privilege bit stays off. NOBYPASSRLS is the entire point: it makes the
--    existing FOR ALL TO PUBLIC policies bind this role.
CREATE ROLE elvyn_app WITH LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;

-- 2. Resolve helper objects the runtime needs: pgvector's vector type and <=>
--    operator and pgcrypto's gen_random_uuid() live in the extensions schema.
--    Role-level setting so every session (including pooled ones) resolves them.
ALTER ROLE elvyn_app IN DATABASE <database> SET search_path = public, extensions;
GRANT CONNECT ON DATABASE <database> TO elvyn_app;
GRANT USAGE ON SCHEMA public, extensions TO elvyn_app;

-- 3. Table DML. Fifteen tables need full row access (RLS policies scope rows
--    per user or maintenance job); the tombstone table is append-only to match
--    its SELECT/INSERT-only policies (defense in depth, beyond the policies).
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
  public.users, public.feature_entitlements, public.tasks, public.task_series,
  public.task_events, public.task_event_outbox, public.brain_dumps,
  public.checkins, public.memory_chunks, public.memory_index_attempts,
  public.ai_conversations, public.ai_interactions, public.pending_actions,
  public.ai_usage_logs, public.wins
TO elvyn_app;
GRANT SELECT, INSERT ON TABLE public.deleted_user_identities TO elvyn_app;

-- 4. Future tables created by later migrations inherit the same DML grants
--    automatically (replace <migration_owner> with the SUPABASE_DB_URL role).
--    NOTE: grants alone are not enough for new tables — each future table
--    migration must still add ENABLE+FORCE RLS and owner policies (§6.1.2
--    test enforces this in CI).
ALTER DEFAULT PRIVILEGES FOR ROLE <migration_owner> IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO elvyn_app;

-- 5. Consistency hardening: match the sibling trigger functions.
REVOKE ALL ON FUNCTION public.purge_memory_chunks_when_memory_disabled() FROM PUBLIC;
```

Deliberately NOT granted: `SUPERUSER`, `BYPASSRLS`, `CREATEDB`, `CREATEROLE`,
schema `CREATE`, `TRUNCATE` (covered by withholding — note `DELETE` suffices
for the deletion path), `EXECUTE` on the trigger functions (firing needs none;
direct calls stay impossible), any grant on `auth.*`, `storage.*`, or
`alembic_version`, and any policy change whatsoever.

Fallbacks if live verification (§5) surprises:

- Pooler refuses the custom role → point `DATABASE_URL` at the direct host;
  the app's own `QueuePool` (3+1 per process) already bounds connections.
- `extensions` USAGE missing for the role → statement 2 already grants it.
- `gen_random_uuid()` / `<=>` not executable → add explicit
  `GRANT EXECUTE ON FUNCTION ...` after identifying the exact objects live.

## 8. Required tests and their results

### 8.1 Baseline run (this assessment, 2026-12-13)

`python -m pytest -q` in `change-backend` (twice, exit 0 both times):

```text
523 passed, 18 deselected, 53 subtests passed
```

The 18 deselected are the `postgres_integration` marker (excluded by
`pytest.ini`): 10 in `test_rls_postgres.py`, 5 in `test_memory_postgres.py`,
3 live-concurrency in `test_phase6_reliability.py`. Per `docs/testing.md` and
the suites' own docstrings, the 523-test default suite is mocked,
statement-level, and migration-source-level: it proves wiring, ordering,
allowlists, and migration contents — **not** PostgreSQL enforcement.

### 8.2 Ten-item verification mapping

| # | Requirement | Existing real-PG test | Gap |
|---|---|---|---|
| 1 | A reads own records | `test_cross_user_select_denied` | — |
| 2 | A cannot read B's, unfiltered query | `test_cross_user_select_denied` (`SELECT title FROM tasks`, no `WHERE`) | — |
| 3 | A cannot update/delete B's | `test_cross_user_update_delete_blocked` (rowcount 0), `test_ownership_reassignment_blocked` | — |
| 4 | A cannot insert as B | `test_cross_user_insert_blocked` | — |
| 5 | Missing context denies | `test_missing_context_fails_closed` (select `[]`, insert raises) | — |
| 6 | Malformed context cannot grant | Only unknown *job* name (`test_maintenance_job_passes_and_unknown_is_denied`) | **NEW**: `''`, garbage, uppercase-UUID, and valid-but-absent UUID as `app.current_user_id` → `[]` + no error; plus simulated pooler-`''` persistence across commits on one pooled connection |
| 7 | No pooled-identity leak | `test_no_leak_across_pooled_transactions` (`pool_size=1`, A → none → B) | Design-covered for pooler `''` via `NULLIF` (§4); the NEW item-6 test pins the `''` regression directly |
| 8 | Nested tx / rollback leaves no stale context | — | **NEW**: savepoint rollback keeps the stamp (query still scoped); full rollback + `RLSAwareSession` restamps on next statement; rollback-then-new-user re-stamps to the new user only |
| 9 | Background jobs set intended context | `test_maintenance_job_passes_and_unknown_is_denied`, sweeper-scoped policies | Optional: run `_index_source_async` (per-owner Celery path) against the disposable DB |
| 10 | Full functionality under the restricted role | `test_privileged_deletion_works_through_designed_path`, `test_consent_and_indexing_flows_with_context` (as owner) | **NEW (key)**: run the whole integration set with the test URL authenticated **as the restricted role**, plus a service smoke pass (ensure profile, create/complete task, memory index+search, AI usage consume, deletion) |

### 8.3 Disposable-database setup (explained, NOT executed)

The integration suites require a disposable PostgreSQL named `*test*`,
migrated to head, and refuse any other target (fail-closed guards verified in
all three files). Two fixture facts matter:

1. `users.id → auth.users.id` FK is live in the migration chain, so a fresh
   database needs a stub `auth.users(id uuid PRIMARY KEY)` table (plus
   fixture rows per test user) created *before* `alembic upgrade head`.
   Without it, every current integration test fails on FK violation — this
   strongly suggests the suites have never run green against a fresh
   database, and the NEW tests must include the stub fixture.
2. `CREATE EXTENSION vector WITH SCHEMA extensions` requires a PostgreSQL
   with pgvector installed (any recent PG + pgvector; no second Supabase
   project).

Setup order: create `elvyn_rls_test` → install pgvector → create stub
`auth.users` → `alembic upgrade head` with the owner URL → run each suite
with its `*_TEST_DATABASE_URL` (first as owner for policy verification, then
as `elvyn_app` for item 10). Teardown: drop the database.

### 8.4 Results status

- Default suite: PASS (above), proves wiring only.
- Real-PG suites: NOT RUN in this assessment (no database was touched, per
  the approval boundary). They are identified, mapped, and their gaps
  specified — execution belongs to the approved implementation phase.

## 9. Risks, rollback plan, and deployment order

### 9.1 Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Supavisor pooler refuses custom-role auth | Low–medium (unverified) | Cutover blocked, no outage | Pre-check with `psql` as the new role before swapping; fallback to direct connection |
| `extensions` schema / helper functions not visible to new role | Low–medium (unverified) | Memory/UUID-default queries error loudly at startup smoke | §7 statements 2–3 + explicit `EXECUTE` fallback; caught by item-10 run |
| Some runtime path needs an ungranted privilege | Low (full audit: DML-only, no DDL/streams/dblink) | Loud SQL errors on that path | Item-10 smoke pass on disposable DB as the role, then preview-URL soak |
| RLS evaluation cost on hot paths | Certain, negligible (equality on already-filtered indexed queries) | None expected | Compare p95 before/after on preview |
| Pooler preserves a *full UUID* (not `''`) across transactions | Not observed; only `''` documented | Would be a leak — but any non-matching value still denies; a leak needs the *next* user's exact UUID to persist, which contradicts the observed reset-to-empty | Item-6/7 tests + text-compare design; monitor for cross-user 404 anomalies post-cutover |
| Accidental future swap back to owner URL | Medium over time | Silent loss of RLS (today's state) | §6.1.1 startup guard (recommended) |
| New table shipped without RLS later | Medium over time | Unprotected table (grants still apply, policies don't) | §6.1.2 coverage test + §7 default-privileges note |

### 9.2 Rollback

Instant and data-safe: repoint `DATABASE_URL` to the previous owner URL and
restart API/workers. No data, policy, or schema change is involved in either
direction. Leave `elvyn_app` in place (revoke `LOGIN` only after a stable
soak) so re-cutover is trivial.

### 9.3 Deployment order (after report approval)

1. Approve this report; approve the §3 read-only live checks.
2. Run §3 checks; confirm §5 items 1–4 (pooler auth, extensions visibility,
   helper EXECUTEs, policy drift).
3. Create `elvyn_app` + §7 grants on live (purely additive; zero downtime,
   zero behavior change while `DATABASE_URL` still points at the owner).
4. Build the disposable test DB (§8.3); run all integration suites as owner,
   then as `elvyn_app`; add the NEW item-6/8/10 tests; fix the auth-stub
   fixture.
5. Implement the §6.1 guard + coverage test; full default suite green.
6. Swap `DATABASE_URL` on preview/staging; soak (chat, tasks, memory,
   deletion, celery sweep/outbox); compare error rates and p95.
7. Swap production `DATABASE_URL`; monitor; keep owner credentials for
   migrations only.

## 10. Records and migrations needing attention

1. **No data migration is needed.** The cutover changes no rows, tables,
   policies, or ownership — only the role behind `DATABASE_URL`.
2. **`9f3c2b7a41de` is a reconstructed baseline** (original file lost; parent
   `b318d2f7c641` is evidence-based, not proven; downgrade raises). Do not
   rewrite or reorder it; the §7 `REVOKE` addition belongs in a *new*
   migration, never an edit.
3. **No orphan-record risk from the cutover**: inter-table FKs and the
   `auth.users` cascade are unchanged, and RLS does not alter constraint
   enforcement.
4. **Future-table rule**: every migration that creates a table must also add
   `ENABLE + FORCE RLS` and owner policies in the same migration; the §6.1.2
   test enforces it.
5. **No existing policy needs weakening or replacement.** The `TO PUBLIC` +
   GUC design is exactly what makes a non-bypass role safe without policy
   edits.

## Appendix A — Verified facts vs assumptions

| Statement | Status | Basis |
|---|---|---|
| Runtime uses `postgres`/`BYPASSRLS=true` today | Verified (repo) | `docs/production-deployment.md`; live `pg_roles` re-check pending |
| 16/16 tables ENABLED + FORCED with the inventoried policies | Verified (repo) | `2bc3a4d67e95`, `bad3ba06abc1`, `c6a9e3d1b742`; live `pg_policies` diff pending |
| No GRANTs / no extra roles exist | Verified (repo) | Full migration search; live `pg_roles`/`role_table_grants` pending |
| Identity path, stamping order, all 56 routes | Verified (repo) | Code + AST route audit + ordering tests |
| SET LOCAL / savepoint / ContextVar semantics | Verified (PostgreSQL + asyncio documented behavior) | Design analysis; item-8 test will pin empirically |
| Pooler reports `''` post-transaction | Secondhand (prior live observation, migration docstring) | Item-6/7 tests will re-pin against the real backend |
| No `auth.uid()` / JWT-claim / role-membership dependence | Verified (repo) | Migration + code search |
| Integration suites never run green on a fresh DB | Inference (FK-blocker unaddressed in fixtures) | Item-10 run will confirm or refute |
| Custom role works on the pooler endpoint | Assumption | Must verify live (§5.1) before cutover |
| `extensions` USAGE + helper EXECUTEs visible to new role | Assumption | Must verify live (§5.2–3); grants pre-included |

---

**STOP — end of report.** No role was created, no credential modified, no URL
changed, no SQL executed against the live database, no migration applied, and
nothing was committed, pushed, deployed, or built. Awaiting explicit approval
before any implementation step.
