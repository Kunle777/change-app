# Unified maintenance runner — Railway Cron configuration

The unified runner (`change-backend/app/maintenance_runner.py`) executes the
four useful scheduled background operations through the existing business
logic, with no Celery, Kombu, or Redis involvement:

1. RAG memory indexing sweep (`sweep_memory_index`)
2. Recurring-task occurrence generation, series + legacy
   (`run_recurring_maintenance`)
3. Overdue-task event recording (`record_overdue_task_events`)
4. Task-event outbox delivery (`deliver_task_event_outbox`)

It is deployed as a Railway Cron service, not as a change to the API,
Worker, or Beat services. Each operation runs in its own session with
independent commits: one operation's failure never rolls back the others,
and the run exits nonzero if any operation failed.

## Cron service settings

| Setting | Value |
|---|---|
| Root directory | `change-backend` |
| Schedule | `0 * * * *` (hourly) |
| Command | `python -m app.maintenance_runner` |
| Required variables | `DATABASE_URL`, `GEMINI_API_KEY` |
| Optional variables | `SWEEP_LIMIT=50` (memory batch size per source kind, 1–1000), `OUTBOX_LIMIT=100` (outbox batch size, 1–1000) |

- `DATABASE_URL` must be the same restricted-role (`elvyn_app`) Supabase URL
  the API uses at runtime. Never use `SUPABASE_DB_URL` or migration credentials.
- `REDIS_URL` is not required by this runner. The process imports neither
  Celery, Kombu, nor Redis (covered by an import test).
- The process is short-lived: it runs the four operations once, prints one
  JSON result line, closes all database sessions and engines, and exits.
- Exit codes: `0` ok (including `skipped_locked`), `1` runtime error or
  partial failure (any operation failed), `2` configuration error
  (missing `GEMINI_API_KEY` or an invalid batch limit).

## Remaining Redis dependencies (block Redis retirement)

This runner itself needs no Redis, but Redis cannot be retired yet:

- The memory fast path (`enqueue_memory_source_index` →
  `index_memory_source_job.delay()`) still publishes to the Celery broker.
  Publish failures are caught, logged, and recovered by the sweep, but the
  broker must stay up for the fast path to work. Removing `.delay()` is
  future work and is intentionally not part of this commit.
- API rate limiting follows `RATE_LIMIT_STORAGE_URI` → `REDIS_URL` →
  in-process memory. Until the API sets `memory://` (or equivalent), it
  shares the Redis store.
- Beat and Worker need the broker until the cutover sequence below is
  complete.

## Cutover sequence (do not skip steps)

1. Deploy the backend commit containing the runner (no behaviour change yet:
   Beat still owns all four schedules).
2. Create the Railway Cron service with the settings above.
3. Watch two or three cron ticks and confirm the JSON lines (see below).
   Temporary overlap with Beat is wasteful but safe (content-hash guards,
   unique upserts, `SKIP LOCKED`, per-deadline overdue dedupe).
4. Only after cron is verified operational, remove the four corresponding
   entries from the Beat schedule in `change-backend/celery_app.py` and
   redeploy. Do not stop Worker/Beat, delete Redis queues, or change
   production variables until then.
5. Confirm the next cron ticks still report `ok` and background work continues
   (memory indexing, recurring generation, overdue events, outbox delivery).
6. Deploy exactly one Cron service: this unified runner, hourly. Do not
   also deploy the legacy standalone RAG sweep runner (`app.memory.sweep_runner`)
   as a second schedule — its sweep is included here. Delete the standalone
   runner module and its doc only after step 5.

## Concurrency

Overlapping executions serialize on a fixed session-level PostgreSQL
advisory lock (`elvyn:unified-maintenance-runner`, session-scoped because
the operations commit internally, always released in `finally`). A runner
that finds the lock held exits `0` with
`{"status": "skipped_locked", ...}` instead of duplicating work. The lock
id differs from the standalone sweep runner's so the two can overlap
during the transition.

## Reading the logs

Every run prints exactly one JSON line to stdout:

- `{"status": "ok", "failed_operations": [], "operations": {...},
  "duration_seconds": ...}` — all four operations succeeded. Each entry
  under `operations` carries its own `status`, stats, and
  `duration_seconds`.
- `{"status": "partial", "failed_operations": ["overdue"], ...}` —
  exit code `1`. The named operations failed; the rest committed normally.
  The failing entry's `error` field holds `ExceptionType: message`, and
  the full traceback is in the service logs (stderr).
- `{"status": "skipped_locked", "reason": ...}` — exit code `0`. Another
  runner (or an overlapping Beat job hitting the same lock) was active;
  no work was done. Occasional skips are normal; every tick skipping
  means the schedule is tighter than one run's duration.
- `{"status": "error", "error": ...}` — exit code `1` or `2`. The run
  never started: a configuration problem (`GEMINI_API_KEY`, `SWEEP_LIMIT`,
  `OUTBOX_LIMIT`) or a database connection failure.

Diagnosing a failed run: find the tick's JSON line, read the failing
operation's `error`, then check stderr around the same timestamp for the
traceback. The operation order is fixed — `memory_sweep`, `recurring`,
`overdue`, `outbox` — so entries after a failure still ran and committed
unless they also report `failed`.
