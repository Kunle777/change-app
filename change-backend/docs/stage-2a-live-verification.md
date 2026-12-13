# ELVYN — Stage 2A: Live PostgreSQL Security Verification

- Date: 2026-12-13. Scope: read-only inspection ONLY (authorized items 1–9).
- Method: catalog `SELECT`/`SHOW` queries over `default_transaction_read_only=on`
  sessions, each in a rolled-back transaction; `pg_catalog` /
  `information_schema` only, never user tables; `rolpassword` never selected;
  no URL or secret printed. Supabase docs consulted for pooler behavior.
- No role created/altered, no grant/revoke, no URL changed, no write SQL, no
  migration, no code change, no commit/push/deploy/build. Scripts used live in
  `$env:TEMP` (`live_verify_2a.py`, `live_verify_2b.py`, `live_verify_2c.py`),
  not in the repo.

## Headline

1. Live RLS posture matches the migration inventory with **zero policy drift**:
   16/16 tables ENABLED + FORCED, 32 policies, exact expressions.
2. The proposed `elvyn_app` role **already exists live and is
   implementation-ready**: correct attributes, password set, full DML grants,
   schema USAGE, CONNECT, database-scoped `search_path=public, extensions`,
   and default privileges for future tables. No correction to the
   assessment's §7 proposal is needed (one cosmetic deviation noted below).
3. Two corrections to the assessment: `postgres` is `rosuper=false` (not a
   true superuser; bypass comes from `rolbypassrls=true`), and the
   `users → auth.users` FK is **absent live** although migration
   `89bc214e3a37` declares it (drift, decision needed).
4. Remaining unknowns are small: live pooler auth as `elvyn_app` (docs say
   yes; attempt needs the role password), the role's password provenance,
   and the cause of the missing FK.

## 1. Verified live findings (by authorized item)

### (1) Runtime and migration roles

- `DATABASE_URL` and `SUPABASE_DB_URL` are **identical except driver**
  (`postgresql+asyncpg` vs `postgresql`): user `postgres.<project-ref>`,
  host `aws-0-eu-west-1.pooler.supabase.com`, port `5432`, db `postgres`.
  Separation today is nominal (two env vars, one account) — exactly as the
  assessment's production doc described.
- `SELECT current_user` → `postgres`. Server: PostgreSQL 17.11.
- Port 5432 on the pooler host = Supabase **shared pooler, session mode**
  (per official docs table; 6543 would be transaction mode). Correction to
  the assessment's working assumption of transaction mode: session mode pins
  a server connection per client connection. The `SET LOCAL` + `NULLIF`
  fail-closed design is unaffected (settings stay transaction-scoped).

### (2) Role attributes (live `pg_roles`)

| Role | super | bypassrls | createdb | createrole | login |
|---|---|---|---|---|---|
| `postgres` | false | **true** | true | true | true |
| `service_role` | false | **true** | false | false | false |
| `authenticator` | false | false | false | false | true |
| `anon`, `authenticated` | false | false | false | false | false |
| `elvyn_app` (pre-existing) | false | false | false | false | true |

`elvyn_app`: `rolinherit=true`, no connection limit, password IS set
(presence only — value never read), no role-global `rolconfig`.

### (3) RLS ENABLE/FORCE status (live `pg_class`)

All 16 application tables: `relrowsecurity=true`, `relforcerowsecurity=true`.
Additionally `alembic_version` is ENABLED but not forced with zero policies
(Supabase's `rls_auto_enable` helper does this automatically). The runtime
never touches `alembic_version`; harmless. Owner of all tables: `postgres`.

### (4) Policy definitions (live `pg_policies`, 32 rows — zero drift)

- 14 tables × (`*_owner_access` ALL + `*_maintenance_access` ALL), owner
  expression `(col)::text = NULLIF(current_setting('app.current_user_id',
  true), '')` including the `users.id` variant; maintenance expression is the
  exact 5-job `IN` list; all `TO PUBLIC`.
- `memory_index_attempts`: owner ALL + single-job sweeper ALL.
- `deleted_user_identities`: `*_owner_select` (SELECT) + `*_owner_insert`
  (INSERT) only — append-only confirmed live.
- No extra, missing, or altered policies. No `auth.uid()` anywhere.

### (5) Grants, ownership, default privileges

- Ownership: every `public` table/sequence/function owned by `postgres`.
- No custom table GRANTs exist beyond Supabase defaults plus the `elvyn_app`
  set: `anon`/`authenticated`/`service_role` hold full DML on all 17 tables
  (standard Supabase defaults). Effective Data-API exposure is closed: with
  no GUC context the `TO PUBLIC` policies deny `anon`/`authenticated`.
- Default privileges: Supabase standard sets, plus
  `elvyn_app=arwd` on future `public` tables for owner-created objects —
  the assessment's §7 statement 4 is already in place.
- Trigger-function EXECUTE: `anon`/`authenticated`/`service_role` hold
  explicit EXECUTE on **all three** `SECURITY DEFINER` trigger functions,
  including the two whose migration ran `REVOKE ... FROM PUBLIC` (Supabase
  function default-privileges re-grant per-role at creation; the migration
  removed only the `PUBLIC` pseudo-grant). Direct invocation is a verified
  no-op (NULL `NEW`/`OLD` guards every body). Optional hardening at
  implementation: explicit per-role `REVOKE EXECUTE` (additive, cannot break
  triggers). `elvyn_app` holds zero function EXECUTEs. `handle_new_user`
  (Supabase auth hook, `search_path=""`) and `rls_auto_enable` are standard.

### (6) Extensions visibility and pgvector

Live extensions in schema `extensions`: `vector 0.8.2`, `pgcrypto 1.3`,
`uuid-ossp 1.1` (+ `pg_stat_statements`, `plpgsql`, `supabase_vault`).
`PUBLIC` has EXECUTE on all vector operators/functions and both
`gen_random_uuid` copies — but `PUBLIC` does **not** have USAGE on the
`extensions` schema. A fresh role would fail to resolve `vector`/`<=>`;
`elvyn_app` already has `USAGE ON SCHEMA public, extensions`,
`CONNECT`, and database-scoped `search_path=public, extensions`
(`pg_db_role_setting`), so resolution is confirmed. Belt-and-braces:
PG 17 also provides builtin `pg_catalog.gen_random_uuid()`, which resolves
regardless of `search_path`.

### (7) Helper-function EXECUTE — resolved, no grants needed

`has_function_privilege('public', ...)` is true for `<=>`/`<->`/`<#>`
operators and `gen_random_uuid`; vector ACLs carry `=X` (PUBLIC EXECUTE).
Nothing to grant.

### (8) Pooler support for the restricted role (no role created)

- Official Supabase docs state shared-pooler custom-role usernames take the
  form `[ROLE].[PROJECT-REF]` in both session and transaction mode, i.e.
  `elvyn_app.<project-ref>` on the existing pooler host:port. Session mode
  is the documented fit for a persistent backend on IPv4.
- Therefore the cutover URL is the same host/port/database with the
  role-qualified user and the role's password; no endpoint change.
- One step remains impossible without credentials: an actual auth attempt as
  `elvyn_app` (needs its password). First item of the implementation phase.

### (9) URL configuration and separation (no credentials printed)

Both URLs share one owner account (item 1); passwords are SET in both
(presence only). Driver split is correct. Cutover changes only `DATABASE_URL`
(user + password); `SUPABASE_DB_URL` stays the owner account for Alembic.

## 2. Pre-existing `elvyn_app` role — readiness check

| Requirement (assessment §7) | Live state |
|---|---|
| `LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE` | Exact match |
| Password set | Yes (provenance unknown — see §4) |
| `CONNECT`, `USAGE` on `public` + `extensions` | Yes |
| DML on 16 tables | Yes, all four privileges on all 16 |
| `search_path` resolving `extensions` | Yes (`ALTER ROLE ... IN DATABASE`, DB-scoped) |
| Default privileges for future tables | Yes (`arwd`) |
| No function EXECUTEs | Yes (zero rows) |

Deviation (cosmetic): `deleted_user_identities` carries full DML instead of
the proposed SELECT+INSERT-only. RLS still denies UPDATE/DELETE (no policy),
so behavior is identical; optionally tighten with `REVOKE UPDATE, DELETE`
at implementation.

## 3. Drift found: `users → auth.users` FK absent live

Live `public.users` carries exactly one constraint: `users_pkey`. Migration
`89bc214e3a37` declares `users_id_fkey REFERENCES auth.users(id) ON DELETE
CASCADE`, and live Alembic head is `c6a9e3d1b742` (a descendant), so the
chain and the database disagree. Impact: (a) no live breakage — the app
deletes via API + service, never relying on the FK; (b) a fresh disposable
DB migrated to head WOULD create the FK, so the assessment's auth-stub
fixture requirement stands; (c) future `alembic check` / autogenerate runs
will flag the difference. Decision needed at implementation: re-add the FK
(brief `ACCESS EXCLUSIVE` + validation scan) or codify its removal in a new
migration. No action taken (read-only boundary).

## 4. Credential generation/storage procedure (design requirement)

Backend hosting is undocumented in the repo (no render/fly/railway/docker
descriptor; Redis is Upstash; frontend is EAS), so the procedure is
host-agnostic; confirm the exact console/CLI at implementation:

1. Generate on the operator machine only: 32+ random bytes from the OS
   CSPRNG (e.g. `openssl rand -base64 32` or `python -c "secrets..."`).
   Never in SQL files, source, chat, reports, tickets, or terminal logs
   beyond the single install step.
2. Install as the host's secret/env value: set `DATABASE_URL` to the
   pooler URL with user `elvyn_app.<project-ref>` and the new password, via
   the hosting dashboard or secret manager (not via committed files; local
   `.env` stays local-only and gitignored).
3. Verify with a read-only connection test (`SELECT current_user,
   rolbypassrls FROM pg_roles WHERE rolname = current_user` expects
   `elvyn_app / false`), then run the app smoke pass.
4. Because the live `elvyn_app` password has unknown provenance/storage,
   rotate it during implementation through this same procedure (owner
   session `ALTER ROLE`, update stored secret, drain old sessions). No
   rotation performed now (credential boundary).

## 5. Test preparation: disposable-DB feasibility

Feasible with setup (nothing created — determination only):

- No local `psql`/`pg_ctl`/Postgres service. Docker Desktop client is
  installed but its **daemon is down** — starting Docker Desktop (user
  action) is the prerequisite, or install PostgreSQL 17 + pgvector natively.
- Required image/binaries: PG 17 + `pgvector` (e.g. `pgvector/pgvector:pg17`;
  one image download at implementation time, nothing fetched now).
- Setup order (unchanged from assessment §8.3, FK finding incorporated):
  create `*test*` DB → stub `auth.users(id uuid PK)` + fixture rows BEFORE
  migrating (fresh builds create the FK per `89bc214e3a37`) → `alembic
  upgrade head` via owner URL → run the three `*_TEST_DATABASE_URL` suites
  as owner, then as `elvyn_app` (needs role password at implementation).
- The three gap tests (malformed context, savepoint rollback, restricted-role
  full run) are specified but unwritten — writing them is a code change,
  forbidden in this stage.

## 6. Unresolved assumptions (residual)

1. Live pooler authentication as `elvyn_app` (docs-affirmed; attempt needs
   the role password — first implementation step).
2. Who created `elvyn_app`, and where its password is stored (ask the
   operator / inspect the host secret store; rotate regardless per §4.4).
3. Cause of the missing `auth.users` FK (manual drop vs history) — ask the
   operator before choosing re-add vs codify-removal.
4. Empirical re-confirmation of the pooler `''` quirk (covered by the
   to-be-written item-6 test).

## 7. Exact next implementation steps (awaiting approval)

1. Approve implementation; confirm backend host (for §4 console steps) and
   the FK decision (re-add vs codify removal).
2. Rotate `elvyn_app` password via §4 procedure; verify
   `current_user=elvyn_app, rolbypassrls=false` through the pooler URL.
3. (Optional hardening, additive only) `REVOKE UPDATE, DELETE ON
   deleted_user_identities FROM elvyn_app`; explicit per-role `REVOKE
   EXECUTE` on the three trigger functions; `REVOKE ... FROM PUBLIC` parity
   for `purge_memory_chunks_when_memory_disabled` via a new migration.
4. Start Docker Desktop; build the disposable PG17+pgvector `*test*` DB with
   the `auth.users` stub; migrate to head.
5. Write the three gap tests; run all integration suites as owner, then as
   `elvyn_app`; add the startup BYPASSRLS guard + migration-coverage test.
6. Swap `DATABASE_URL` on preview/staging; soak; swap production; monitor.

---

**STOP — end of Stage 2A.** Read-only inspection only. No role, grant,
credential, URL, policy, code, migration, deployment, or build action was
taken. Awaiting explicit approval.
