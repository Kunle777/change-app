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

## Worker and queues

Run a separate Celery worker using the default `celery` queue. All currently
registered tasks use that queue, including memory indexing, task-event
delivery, and recurring-task generation:

```text
celery -A celery_app.celery_app worker --loglevel=INFO --concurrency=2 --queues=celery
```

Celery database sessions use `NullPool` because each task creates and closes
its own asyncio event loop. Each concurrently active database task uses at most
one connection and has the same 30-second client-side command timeout. Start
with low concurrency and increase only after measuring database and provider
capacity.

Reminder notifications are device-local. The backend does not send push
reminders or run a reminder-delivery schedule; the legacy task name only
acknowledges messages already in the queue.

## Beat and Redis

Run exactly one Beat scheduler:

```text
celery -A celery_app.celery_app beat --loglevel=INFO
```

Beat schedules recurring-task generation hourly, overdue-task event recording
and task-event outbox delivery every minute, and memory-index recovery every
15 minutes. Beat publishes jobs; workers execute them.

`REDIS_URL` configures the Celery broker and result backend. API rate limits
use `RATE_LIMIT_STORAGE_URI` when set and otherwise share `REDIS_URL`, so
multiple API processes enforce limits against the same Redis store. If Redis
is not configured for rate limiting, the library falls back to process-local
storage and limits are not shared across API processes. Setting
`RATE_LIMIT_STORAGE_URI=memory://` selects that process-local storage
explicitly: enforcement still works, but each Uvicorn worker and each
replica counts independently, so a multi-replica deployment must keep a
shared Redis store for global limits. The backend test suite defaults to
`memory://` (see `tests/conftest.py`) so tests never spend production
Upstash commands; explicitly setting the variable overrides the default.
Redis should be monitored independently and sized for both broker and
rate-limit traffic.

## PostgreSQL capacity

Budget client connections before increasing replicas:

```text
maximum API pool connections
  = API process count * (DB_POOL_SIZE + DB_MAX_OVERFLOW)
maximum worker task connections
  <= sum of active Celery task concurrency
additional connections
  = migrations + administration + monitoring
```

Keep headroom below the PostgreSQL or pooler limit. Configure the API with the
least-privilege `DATABASE_URL`; reserve `SUPABASE_DB_URL` for controlled
migration execution. `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT`, and
`DB_POOL_RECYCLE` can be set per deployment. Do not increase API processes or
worker concurrency without recalculating the connection budget.

## Current runtime-role limitation

The configured `DATABASE_URL` currently resolves to the PostgreSQL `postgres`
role, which has `BYPASSRLS=true`. The API connection can therefore bypass row
level security policies, including forced RLS. This is a separate security
limitation; using the same account for the explicitly configured
`SUPABASE_DB_URL` does not make the runtime connection restricted.
