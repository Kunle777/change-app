# Backend production topology

Run the API, Celery worker, and Celery Beat as separate services. Do not start
Beat in more than one replica: duplicate schedulers will enqueue duplicate
periodic jobs. The API and workers require the same Redis broker configuration
and application database configuration.

## Release checklist

Every backend deploy must run migrations before the new code takes traffic:

```text
cd change-backend
alembic upgrade head
```

Alembic uses `SUPABASE_DB_URL` (migration owner) exclusively; the runtime
`DATABASE_URL` is never used for migrations. Skipping this step breaks every
path the new columns touch at once (on 2026-12-20, task creation, task
lists, and chat action staging all 500'd with "column does not exist"
because `a7e4c1d9f306` had not run). The API now refuses to boot when a
required column is missing (`app/schema_guard.py`), so a skipped migration
fails the deploy loudly instead of serving 500s.

## API

Run Uvicorn from `change-backend` with one or more API processes:

```text
uvicorn main:app --host 0.0.0.0 --port $PORT
```

`GET /health` is a liveness probe. `GET /health/ready` checks PostgreSQL and
returns `503` without exposing connection details when the database is
unavailable. `/health/db` remains authenticated.

The async SQLAlchemy pool is process-local. Defaults are `DB_POOL_SIZE=3`,
`DB_MAX_OVERFLOW=1`, `DB_POOL_TIMEOUT=10`, and `DB_POOL_RECYCLE=300`. Each API
process can therefore open up to four pooled connections. The client-side
PostgreSQL command timeout is 30 seconds.

## Background work (hourly Cron)

Background work runs through one Railway Cron service, not Celery:

```text
python -m app.maintenance_runner
```

Each hourly run executes the memory-index sweep, recurring-task
generation (series + legacy), overdue-event recording, and task-event
outbox delivery with independent commits, guarded by a session-level
PostgreSQL advisory lock. See `docs/maintenance-runner-cron.md` for the
service settings and cutover steps. There are no Beat schedules and no
worker queues in code; the legacy Worker/Beat services must be stopped
by the operator.

Cron database sessions use `NullPool` with a fresh engine per operation.
A run holds at most two concurrent connections (the lock session plus
the one active operation) and has the same 30-second client-side
command timeout.

Reminder notifications are device-local. The backend does not send push
reminders or run a reminder-delivery schedule.

## Redis (rate-limiter fallback only)

Celery, Kombu, and the broker/result backend are removed. The only
remaining `REDIS_URL` consumer is API rate limiting: limits use
`RATE_LIMIT_STORAGE_URI` when set and otherwise share `REDIS_URL`, so
multiple API processes enforce limits against the same Redis store.
Setting `RATE_LIMIT_STORAGE_URI=memory://` selects process-local
storage explicitly: enforcement still works, but each Uvicorn worker
and each replica counts independently, so a multi-replica deployment
must keep a shared Redis store for global limits. The backend test
suite defaults to `memory://` (see `tests/conftest.py`) so tests never
spend production Upstash commands; explicitly setting the variable
overrides the default. Do not delete the Redis resource until the
limiter no longer references it.

## PostgreSQL capacity

Budget client connections before increasing replicas:

```text
maximum API pool connections
  = API process count * (DB_POOL_SIZE + DB_MAX_OVERFLOW)
maximum cron run connections
  = 2 (lock session + the one active operation)
additional connections
  = migrations + administration + monitoring
```

Keep headroom below the PostgreSQL or pooler limit. Configure the API with the
least-privilege `DATABASE_URL`; reserve `SUPABASE_DB_URL` for controlled
migration execution. `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT`, and
`DB_POOL_RECYCLE` can be set per deployment. Do not increase API processes
without recalculating the connection budget (cron overlap self-serializes
on the advisory lock, so concurrent runs never stack connections).

## Current runtime-role limitation

The configured `DATABASE_URL` currently resolves to the PostgreSQL `postgres`
role, which has `BYPASSRLS=true`. The API connection can therefore bypass row
level security policies, including forced RLS. This is a separate security
limitation; using the same account for the explicitly configured
`SUPABASE_DB_URL` does not make the runtime connection restricted.
