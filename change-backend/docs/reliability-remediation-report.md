# ELVYN — Reliability Remediation: Consolidated Report

- Date: 2026-12-20. Scope: brief sections §2–§8 in full, plus the production
  schema guard added after the Dec 20 prod outage.
- Governing brief: "ELVYN — Comprehensive Chat, Task, Scheduling & Coaching
  Reliability Remediation" (2026-12-16), implemented across three commits.

## Commits

| Commit | Date | Scope | Files |
|---|---|---|---|
| `75dacf2` (P0) | Dec 16 | §2A–C chat confirmation/honesty, §4A–C bedtime/midnight/decline | 5 files, +1043/−86 |
| `bea20b2` (P1) | Dec 20 | §2D action separation, §3 idempotency, §4D–F scheduling | 26 files, +1171/−30 |
| `cc100f2` (P2) | Dec 20 | §5 coaching, §6 errors, §7 voice, §8 security, schema guard | 15 files, +864/−68 |

All three are on `main` / `origin main`. P0: `service.py`, `tool_executor.py`,
`action_service.py`, `prompt_builder.py`, `test_p0_chat_reliability.py`.
P1 file list is in the commit; P2 file list is in the commit.

## Fix 1 — Chat action and confirmation reliability (§2)

Root causes: pending proposals could strand in a no-tool model turn on
unrecognized confirmation phrasing; Gemini could claim tools were
"unavailable" or that capabilities "change"; task offers could exist only
in prose with nothing staged; `complete_task` was missing from the
frontend safety filter.

- P0 (§2A): pending-first reply resolution — confirm / reject / clarify /
  correct / new-topic classification before Gemini is involved, so no
  confirmation wording strands a proposal; expired/rejected/executed
  proposals can never re-execute; ownership and expected-state validation
  preserved.
- P0 (§2B): fabricated capability explanations blocked — deterministic
  truthful backend responses plus a leak guard (bare/fenced payload JSON,
  `tool({...})` text calls, payload prose, malformed JSON) and no
  internal-orchestration disclosure.
- P0 (§2C): prose-only action offers eliminated — an offer now requires a
  real tool invocation, validated arguments, a staged `PendingAction`
  where required, and a deterministic response describing it.
- P1 (§2D): `create/update/delete/complete_task` kept distinct with the
  existing confirmation policy; backend + frontend safety filters aligned,
  including the missing `complete_task` handling (`chatSafety.ts`).
- Files: `app/ai/service.py`, `app/ai/action_service.py`,
  `app/ai/tool_executor.py`, `app/ai/prompt_builder.py`,
  `frontend/utils/chatSafety.ts`.
- Tests: brief items 1–9 (`test_p0_chat_reliability.py`: 24 tests across
  PendingReplyClassifier, PendingFirstChat, HonestyGuard;
  `test_p1_…ActionSeparationTests`; `chatSafety.test.ts`).

## Fix 2 — Task execution integrity and duplicate prevention (§3)

Root causes: different-key duplicate submissions could stage twin
proposals; `POST /api/tasks` retries could create duplicate tasks (only a
frontend `saveInFlight` ref guarded it); concurrent confirmations were
untested.

- §3A: stable logical action identity (`action_fingerprint`: tool +
  normalized args) with a partial unique index over open rows — a repeat
  submission reuses the open proposal; concurrent identical stagings
  serialize on the index (loser rolls back and returns the winner's row).
  Genuinely repeated tasks still work (resolved/expired rows never
  collide).
- §3B: `POST /api/tasks` honors `Idempotency-Key` (UUID; 422 otherwise):
  retries return the original row via `create_task_idempotent`; ownership
  is part of the lookup; mobile sends the header (`services/tasks.ts`).
- §3C: pending integrity preserved (user scope, expected-state snapshots,
  `SELECT FOR UPDATE`, safe replays, stale protection, deterministic
  outcomes) with concurrent-confirmation and duplicate-submission tests.
- Files: `app/ai/action_service.py`, `app/ai/models.py`,
  `app/tasks/models.py`, `app/tasks/routers.py`, `app/tasks/service.py`,
  `frontend/services/tasks.ts`, migration `a7e4c1d9f306`.
- Tests: brief items 10–14 (`ActionFingerprintTests`,
  `DuplicateStagingTests`, `DirectTaskIdempotencyTests`,
  `CreateTaskRouteTests`, `PendingIntegrityTests`).

## Fix 3 — Date, deadline, reminder, and timezone reliability (§4)

Root causes: first-clock-mention validation misattributed reminder times;
midnight rendered as 23:59; reminder declines still got the 30-minute
default; reminder defaults differed silently across surfaces; stale
`last_active_timezone` was used when the device knew better; three
different overdue definitions (backend same-evening, frontend date-only,
home double-listing at midnight).

- P0 (§4A): bedtime case — "bed at midnight, remind me at 11:30 PM" yields
  deadline midnight + reminder 11:30 PM with no false validation error;
  each clock binds to its semantic field.
- P0 (§4B): midnight is 00:00 at the start of the named date, never 23:59;
  midnight vs end-of-day vs date-only vs unscheduled distinguished.
- P0 (§4C): eight reminder-decline variants → null reminder; the default
  is never silently applied after a decline.
- P1 (§4D): reminder-default matrix audited and pinned — chat keeps the
  30-minute default for timed deadlines only; manual create, PATCH,
  reschedule untouched; date-only/unscheduled never gain timed reminders
  (see the matrix comment in `tool_executor.py`).
- P1 (§4E): per-request timezone — mobile sends its zone, the backend
  validates it, refreshes the stored zone, and falls back to Lagos;
  stored UTC instants are reinterpreted, never rewritten.
- P1 (§4F): one day-granular overdue definition everywhere (API, coaching
  context, app `isTaskOverdue`); `/overdue` takes the same device zone as
  the day query, so no task lands in both lists.
- Files: `app/ai/tool_executor.py`, `app/ai/freshness_service.py`,
  `app/ai/task_context.py`, `app/ai/routers.py`, `app/ai/schemas.py`,
  `app/tasks/routers.py`, `frontend/services/ai.ts`,
  `frontend/services/tasks.ts`, `frontend/utils/taskDates.ts`,
  `frontend/screens/CreateTaskScreen.tsx`.
- Tests: brief items 15–26 (P0 BedtimeScheduling/ReminderDecline; P1
  ReminderDefaultMatrix, TimezoneFreshness, OverdueParity; updated
  `taskDates/overdueTasks/ai` contract tests both sides).

## Fix 4 — Coaching accuracy and factual grounding (§5, P2)

Root cause: nothing stopped unsupported accomplishment summaries
("accomplished a lot", invented counts), unverified praise, or inferences
presented as memories/facts.

- §5A: accomplishments require counts from context (exact number +
  window); one completion is a single event, never "consistent".
- §5B: praise only with evidence; user statements acknowledged as theirs,
  never as verified; ask when unsure.
- §5C: every claim labeled by source (records, memories, user statements,
  inference); inferences worded as such.
- §5D: warmth preserved — no new restrictiveness; existing warmth rules
  pinned by test.
- Files: `app/ai/prompt_builder.py` (prompt rules only, by design: tone
  grounding has no deterministic checker that would not cause false
  positives).
- Tests: brief items 27–30 (`CoachingPromptTests`, 6 tests).

## Fix 5 — Action error transparency (§6, P2)

Root causes: `_action_response` dropped validation reasons into one
generic message; confirmation dropped nested reasons entirely; one
case was string-matched (`startswith("update_task requires")`); the
select-task confirm path swallowed its own "reply with the number"
guidance; retryable vs not was indistinguishable.

- Nine-code taxonomy (`ERROR_COPY` in `tool_executor.py`):
  `invalid_deadline`, `invalid_reminder`, `reminder_after_deadline`,
  `ambiguous_datetime`, `missing_detail`, `not_permitted` (deliberately
  vague), `invalid_request`, `select_task`, `backend_unavailable` — each
  with a safe message and a retryable flag.
- Validators raise `ActionValidationError(code, message)` (still a
  `ValueError`; messages unchanged for logs); outcomes carry
  `error_code`; confirmation preserves nested code/reason and derives
  `retryable` from the same table the renderer uses, so direct-action
  and confirmation paths render identically.
- Redaction preserved: reasons never interpolate into chat; unknown
  codes fall back to the generic message.
- Files: `app/ai/tool_executor.py`, `app/ai/action_service.py`,
  `app/ai/service.py`.
- Tests: brief items 31–32 (`ErrorCopyTests`, `ValidationCodeTests`,
  `ConfirmationErrorTests`, 16 tests). Three existing assertions were
  updated to the enriched outcome shape (rollback/pending intent kept).

## Fix 6 — Voice and speech input reliability (§7, P2)

Investigated without redesigning the pipeline (OS recognition → editable
input → chat → speakableText → Kore TTS).

- §7A: transcript path audited — `DictationSession`/`TranscriptAccumulator`
  assemble only (trim/join/dedupe, no word substitution); settled text
  moves into the editable input and is never auto-sent; diagnostics carry
  metadata only (no transcript/reply text). The tasks/tax ambiguity is
  deliberately not auto-corrected; new test pins verbatim pass-through.
- §7B: TTS request carries the input text verbatim with neutral style
  prompts and voice Kore — laughter cannot originate from the style
  config; new test pins all three style strings and bans vocal-expression
  vocabulary.
- §7C: no code change — SSE `[DONE]` termination, incomplete-stream
  failure, and 429 handling were already implemented and remain covered
  by existing tests (verified green).
- Files: `frontend/services/voice/dictationSession.test.ts` (+1 test),
  `change-backend/tests/test_gemini_tts.py` (+1 test). No product code
  changed.
- Tests: brief items 33–37.

## Fix 7 — Security and isolation review (§8, P2, documented only)

- Expected state: runtime = `elvyn_app` (NOBYPASSRLS) via `DATABASE_URL`;
  migrations = owner via `SUPABASE_DB_URL` (code-pinned, no fallback).
- All task/pending-action/memory queries are user-scoped twice (app
  filters + 16/16 RLS tables ENABLED+FORCED, zero drift as of Dec 13);
  today's migration adds columns only, so no new policy was needed.
- Workers need no privilege (per-owner + allowlisted maintenance
  contexts; Beat is DB-less); RLS context (`SET LOCAL`) is applied on
  all surfaces with restamp protection.
- Discrepancy documented: `production-deployment.md` still claims the
  runtime is `postgres`/BYPASSRLS, contradicting the Dec 13 cutover
  evidence — operator must confirm the production `DATABASE_URL` user.
- File: `change-backend/docs/section-8-security-review.md`.
- Tests: brief item 38 — existing ownership suites re-run green
  (`test_mvp_isolation`, `test_rls_context`, `test_db_urls`).

## Fix 8 — Production schema guard and release process (P2)

Incident (Dec 20): task creation and task lists failed in production
because migration `a7e4c1d9f306` had not run where the new code was
deployed — every full-row select/insert 500'd with "column does not
exist". Diagnosed via code analysis plus a read-only live schema check
(column lists only; no user data, no writes).

- `app/schema_guard.py` (new): startup probe for required columns; fails
  boot loudly naming the missing migration. Unreachable DB only warns
  (readiness probe owns that case). Deliberately avoids `alembic_version`,
  which the restricted role cannot read.
- `main.py`: startup handler registration (tests never run lifespan).
- `docs/production-deployment.md`: release checklist — `alembic upgrade
  head` before every backend deploy.
- Tests: `test_schema_guard.py` (4 tests: healthy boot, missing-column
  failure naming the migration, unreachable-DB warning, unexpected SQL
  error re-raised).

## Migrations

One migration was created in this remediation:

- `a7e4c1d9f306_chat_task_idempotency_keys.py` (child of `5c46d521a820`):
  adds nullable `pending_actions.action_fingerprint` (partial unique
  index over open rows) and nullable `tasks.client_request_key`
  (partial unique index), powering §3A chat fingerprinting and §3B
  `POST /api/tasks` idempotency. Additive, no backfill, safe to apply
  online. Verified by `test_migration_reconciliation.py` and the §3
  suites. P0 and P2 added no migrations.

PROD ACTION (operator): `cd change-backend && alembic upgrade head`
(uses `SUPABASE_DB_URL`). The Dec 20 outage was this migration not
running where the new code deployed; the P2 guard now fails such
deploys loudly instead of serving 500s.

## Tests added

| File | Tests | Covers |
|---|---|---|
| `tests/test_p0_chat_reliability.py` (P0) | 24 | Brief items 1–9, 15–20 (pending-first, honesty, bedtime, decline) |
| `tests/test_p1_reliability_remediation.py` (P1) | 42 in 9 classes | Brief items 10–14, 21–26 (§2D, §3A–C, §4D–F) |
| `tests/test_p2_coaching_error_voice.py` (P2) | 22 in 4 classes | Brief items 27–32 (§5, §6) |
| `tests/test_schema_guard.py` (P2) | 4 | Fix 8 guard |
| `tests/test_gemini_tts.py` (P2, +1) | 1 | Brief item 34 (§7B style audit) |
| `frontend/.../dictationSession.test.ts` (P2, +1) | 1 | Brief item 33 (§7A verbatim) |
| Frontend contract updates (P1) | extended `ai/chatSafety/overdueTasks/taskDates` suites | §2D/§4E/§4F contracts |

Brief items 35–37 (§7C) were already covered and verified green; item 38
(§8) re-ran the existing ownership suites green. All suites use mocked
AI responses and deterministic fixtures; no live Gemini calls.

## Verification (final, this pass)

- Backend: `658 passed, 18 deselected, 143 subtests passed`, exit 0
  (`python -m pytest -q`, `RATE_LIMIT_STORAGE_URI=memory://` — see
  unresolved item 1).
- Frontend: `437 passed` across 36 suites (`jest --ci`); `tsc --noEmit`
  clean.
- Lint: touched frontend files clean; repo-wide `expo lint` still
  reports the same 29 pre-existing problems in untouched `components/`
  files (unchanged by this work).
- Python compilation clean on all touched files; no migration
  consistency work beyond the reconciled `a7e4c1d9f306`.

## Unresolved issues and severity

1. Upstash Redis at its request cap (500k/500k) — medium. Rate-limited
   routes (voice parse, breakdown, AI chat) fail while exhausted; task
   CRUD is unaffected (not rate-limited). Local runs use the memory
   limiter override until the quota resets or is raised.
2. Production migration pending (operator action, see above) — high
   until run; the fix itself is one safe command.
3. §8 carried items (low, pre-existing): `users → auth.users` FK drift
   decision (re-add vs codify removal); `REVOKE` parity for
   `purge_memory_chunks_when_memory_disabled()`; optional tightening on
   `deleted_user_identities`; authed end-to-end soak as a real user
   (never exercised — no test account).
4. Pre-existing lint errors (23 errors, 6 warnings) in untouched
   `components/` files — low; out of scope, left intact.

## Product decisions needing approval

1. §4D reminder-default matrix (shipped as documented in
   `tool_executor.py`): chat keeps the 30-minute default for timed
   deadlines; manual create / PATCH / reschedule never invent one. Say
   the word if any surface should differ.
2. §8: confirm the production `DATABASE_URL` user is `elvyn_app` (see
   Fix 7), and decide the FK drift (re-add vs codify removal).
3. Nothing else is pending: all other brief choices were resolved with
   the safest backward-compatible option and are noted inline above.

## Rebuild and deploy

- Mobile rebuild: YES for the P1 client changes (Idempotency-Key
  header, per-request timezone, `/overdue?timezone`, `complete_task`
  filter, CreateTaskScreen defaults). P2 touched no shipped client
  code (one test) — no rebuild needed for P2 alone.
- Backend deploy: YES — run `alembic upgrade head` first (Fix 8 guard
  enforces this order by refusing to boot otherwise).

## Compliance statement

- No live database writes were made by the agent in this remediation:
  no migrations executed, no records created/modified, no roles/grants/
  credentials touched. Live access was two read-only exercises only
  (Dec 13 approved inspections; Dec 20 column-list diagnosis).
- No Gemini API calls and no quota consumed: all AI voices are mocked.
- No deployment, APK build, or infrastructure change by the agent.
- Commits `75dacf2`, `bea20b2`, `cc100f2` were created and pushed to
  `origin main` only after explicit approval in their sessions; no
  history was amended or rewritten.
- Existing tests were never weakened to obtain green: the three
  assertions updated for the §6 outcome shape keep their original
  intent (rollback, stays pending, safe copy).

