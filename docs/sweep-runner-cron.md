# Standalone RAG sweep runner — Railway Cron configuration

> **LEGACY — do not deploy.** This standalone runner is superseded by the
> unified maintenance runner ([maintenance-runner-cron.md](maintenance-runner-cron.md),
> hourly `0 * * * *`), which performs the same sweep plus the three task
> operations. The `*/15 * * * *` schedule below is NOT the intended
> production schedule. Do not create a Cron service for this runner
> alongside the unified one; remove this file once the unified runner's
> cutover is verified.

The standalone runner (`change-backend/app/memory/sweep_runner.py`) reuses the
existing `sweep_memory_index()` implementation with no Celery or Redis
involvement. It is deployed as a Railway Cron service, not as a change to the
API, Worker, or Beat services.

## Cron service settings

| Setting | Value |
|---|---|
| Root directory | `change-backend` |
| Schedule | `*/15 * * * *` |
| Command | `python -m app.memory.sweep_runner` |
| Required variables | `DATABASE_URL`, `GEMINI_API_KEY` |
| Optional variables | `SWEEP_LIMIT=50` (per-source-kind batch size, 1–1000) |

- `DATABASE_URL` must be the same restricted-role (`elvyn_app`) Supabase URL
  the API uses at runtime. Never use `SUPABASE_DB_URL` or migration credentials.
- `REDIS_URL` is not required by this runner.
- Exit codes: `0` ok (including `skipped_locked`), `1` runtime error,
  `2` configuration error. Every run prints one JSON result line.

## Cutover sequence (do not skip steps)

1. Deploy the backend commit containing the runner (no behaviour change yet:
   Beat still owns the sweep schedule).
2. Create the Railway Cron service with the settings above.
3. Watch two or three cron ticks: expect `{"status": "ok", ...}` lines and no
   duplicate chunks (content-hash guard + unique upsert make overlap safe).
4. Only after cron is verified operational, remove the `sweep-memory-index`
   entry from the Beat schedule in `change-backend/celery_app.py` and redeploy.
5. Confirm the next cron ticks still report `ok` and memory indexing continues.

## Concurrency

Overlapping executions serialize on a fixed session-level PostgreSQL advisory
lock (`elvyn:memory-sweep-runner`, session-scoped because the sweep commits
internally). A runner that finds the lock held exits `0` with
`{"status": "skipped_locked", ...}` instead of duplicating embedding work.
