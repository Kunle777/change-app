# ELVYN — Upstash Redis Command Usage Audit (Stage 1)

- Date: 2026-12-20. Method: repository inspection + installed-library
  source tracing (celery 5.6.3, kombu 5.6.2, slowapi 0.1.10, limits 5.8.0,
  redis-py 6.4.0) + brokerless config probes (`python -c` imports only).
- No broker connections were opened for this audit unless noted; no
  Upstash, Railway, or database state was changed.

## 1. Files inspected

`celery_app.py`, `app/celery_database.py`, `app/db_context.py`,
`app/tasks_celery.py`, `app/memory/tasks.py`, `app/memory/indexer.py`
(index/sweep), `app/tasks/service.py` (overdue recording),
`app/tasks/task_event_service.py` (outbox), `app/tasks/recurrence_service.py`,
`app/ai/service.py` + `app/braindump/service.py` + `app/checkins/service.py`
(indexing call sites), `app/users/security.py` (limiter),
`app/users/dependencies.py` (auth ordering), `main.py` (handlers, health
probes), `fcm.py`, `change-backend/docs/production-deployment.md`
(worker/beat commands), `requirements.txt`, and kombu 5.6.2
`transport/redis.py` + `transport/virtual/base.py` + `connection.py`
(polling, health checks, option plumbing).

## 2. Current Redis architecture

One Upstash database (`REDIS_URL`) serves three consumers: the SlowAPI
rate limiter (10 routes, ~1 Lua command per request; no
`RATE_LIMIT_STORAGE_URI` override set), the Celery broker, and the Celery
result backend. No other Redis usage exists (FCM is HTTPS; notifications
are device-local; Beat's schedule is a local shelve file). Six app tasks
are registered; four are Beat-scheduled (two every minute, one every 15
minutes, one hourly); `check_reminders` is an unscheduled legacy drain.
Worker runs `--concurrency=2 --queues=celery` (prefork: parent consumes).

## 3. Command sources (dashboard observations mapped)

- **BRPOP (~1/sec per consumer while idle)** — the dominant burn. Kombu
  `brpop_timeout=1` with sleep explicitly disabled re-issues a 1-second
  blocking pop immediately on every timeout: ~86,400 commands/day per
  running worker, with zero tasks. (Verified in kombu source; not shown
  separately on the dashboard excerpt but arithmetically unavoidable.)
- **PING** — kombu default `health_check_interval=25`: every pooled
  connection idle over 25s is pinged (~3,400/day per connection across
  worker, pidbox sub-client, backend clients, Beat, and API producer
  pool), plus one PING per new broker channel.
- **SUBSCRIBE** — remote-control pidbox (one subscription client per
  worker; `worker_enable_remote_control=True` default) plus per-queue
  fanout topics at consumer start. Steady-state minor; its sub-client
  also draws 25s PINGs.
- **CLIENT / HELLO / AUTH** — redis-py 6 handshake per new TCP
  connection: deploys, restarts, pool growth. Spiky, not steady.
- **LLEN** — kombu `_size()` queue checks on consume/restore paths;
  minor steady-state contributor (exact cadence not pinned; hypothesis).
- **LPUSH + result SETEX (+ ack bookkeeping)** — ~3–5 commands per task
  lifecycle across broker and result backend (rate unverified; see §8).
- **Limiter Lua script** — ~1 per request on the 10 limited routes;
  small at current traffic (bandwidth evidence below supports this).

Supporting evidence: 297 MB over 738k commands ≈ 400 bytes/command —
tiny control commands dominating, not payloads. The 119-message backlog
seen Dec 13 shows Beat publishing while little was consumed.

## 4. Necessary vs avoidable

Necessary: task publish + consume + ack (the work itself); limiter
evaluations (abuse protection); one connection set per running process.
Avoidable without behavior change: result-backend writes (nothing reads
results — zero `AsyncResult`/`.get()`/result references in app and
tests); remote-control subscription (no Flower, `inspect`, `control`,
or `revoke` usage anywhere); 25s health PINGs (tunable, with caveats).
 structurally unavoidable in kombu 5.6.2: the 1s BRPOP idle poll is not
 exposed to `broker_transport_options` (verified: `polling_interval` is
 absent from the option allowlist and Transport ignores option kwargs),
 so it cannot be slowed by supported config.

## 5–6. Opportunities, benefits, risks

1. `task_ignore_result=True` — kills result SETEX per task (~1–2 of the
   ~3–5 lifecycle commands). Zero functional risk: results are never
   read; outbox/memory-attempt state lives in Postgres.
2. `worker_enable_remote_control=False` — removes the pidbox
   subscription client, its PINGs, and broadcast handling. Loses
   `celery inspect/control` (revoke, rate-limit, shutdown, stats);
   nothing in the repo or docs uses them.
3. `broker_transport_options = {"health_check_interval": 300}` —
   ~12x fewer PINGs. Risk: dead idle connections noticed up to 5 min
   late (next real command still fails fast and reconnects; the hot
   consumer path never idles, so it is unaffected in practice).
4. Relax the two every-minute Beat jobs (overdue → 15 min, outbox →
   5 min) — saves ~2,500 dispatches/day. Both are idempotent
   (`skip_locked`, once-per-due-date); consumers are coaching-context
   freshness and the event log, which tolerate minutes. Still a
   freshness-SLA change: needs operator approval.
5. `polling_interval` — REJECTED as a dead knob (see §4). No action.
6. Sweep (15 min) and spawn-hourly schedule changes — REJECTED: 96/day
   and 24/day are immaterial (~1% combined), while 6h sweep weakens
   index-recovery SLA and 24h spawn delays new-series occurrences up
   to a day (user-visible).
7. Limiter → `memory://` — separate prior recommendation; out of scope
   here (Celery-focused), limiter is minor at current traffic.

## 7. Ranked recommendations

1. Apply `task_ignore_result=True` (high impact, zero risk).
2. Apply `worker_enable_remote_control=False` (low impact, documented
   ops loss, zero app risk).
3. Consider `health_check_interval: 300` (medium impact, low risk —
   needs the idle-kill caveat validated against Upstash behavior).
4. Approve-or-reject the two Beat relaxations with exact diffs (medium
   impact, freshness-SLA change).
5. Do not pursue 5–7.

## 8. Confirmed vs hypotheses

CONFIRMED (code/source): single shared Upstash DB; 6 tasks / 4
schedules; no result consumption (app + tests); no remote-control
usage; no Flower; BRPOP 1s idle loop; PING 25s default; `polling_interval`
unplumbed; schedule idempotency + consumers; limiter routes + cost.
HYPOTHESES (unmeasured): exact per-service apportionment of the 738k;
worker uptime fraction (full-month running would exceed 2.6M on polling
alone, so uptime was clearly intermittent — consistent with the outage
and backlog sightings, but the fraction is inferred, not observed);
LLEN cadence; Upstash idle-connection kills.
