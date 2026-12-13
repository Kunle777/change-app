# ELVYN — Runtime Smoke Test on `elvyn_app`

- Date: 2026-12-13. Scope: run API + worker + Beat on the already-switched
  `DATABASE_URL` (`elvyn_app`), read-only where data is concerned.
- Guardrails used: API on spare port 8123 (user's 8000 left alone); worker
  pinned to a nonexistent dummy queue so it could not pick up real jobs
  (queue held 119 real messages); Beat run ~20s inside one minute window
  with a fresh temp schedule file so nothing became due; Redis length
  checked before/after; every service I started was stopped afterwards.
- No file, env var, migration, permission, role, or record was changed; no
  synthetic users/records; no Gemini/quota use; no commit/deploy/APK.
  No password, token, or connection string was printed or stored.

## Result table

| # | Check | Verdict | Evidence |
|---|---|---|---|
| 1 | API starts on `elvyn_app` | PASS | Uvicorn "startup complete" on 8123; `/health` → 200 `{"status":"ok"}`; app engine reports `current_user=elvyn_app` |
| 2 | Database health check | PASS | `select(1)=1` through the app's own async engine as `elvyn_app`; endpoint-level `/health/db` needs a session (see 4) |
| 3 | Auth/session verification | PASS | `/health/db` + `/health/ready` → 401 without token and with garbage token; no 500s, no leaks. Positive path needs a real session (see 4) |
| 4 | Read-only authed user-data request | NOT TESTED | No existing test account/session available; creating one is forbidden |
| 5 | Worker starts, connects to Redis | PASS | "Connected to ...", `ready`, all 6 tasks registered, **0 tasks received/executed** |
| 6 | Beat starts, no DB permission errors | PASS | "beat: Starting...", scheduler files initialized, Redis queue length 119 → 119 (published nothing), zero errors; Beat touches only Redis by construction |
| 7 | RLS context applied | PASS | App-code probe: nonexistent UUID stamped via `set_request_user` sees 0 rows, including unfiltered SELECT after commit (restamp path); unknown maintenance job rejected; `RLSAwareSession` confirmed as session class |
| 8 | Logs clean | PASS | Zero matches for traceback/denied/permission/missing/RLS/fatal across API, worker, and Beat logs |

## Notes

- The `unacked` Redis counter moved 1 → 0 during the run from other
  (pre-existing) activity in the shared broker: my worker consumed only the
  dummy queue and my Beat published nothing (length unchanged).
- Service logs live in `$env:TEMP` (`smoke_api.log`, `smoke_worker.log`,
  `smoke_beat.log`); Beat schedule files likewise. Repo untouched.
- Cleanup verified: no `celery.exe` processes remain, nothing listens on
  8123, and the pre-existing listener on 8000 is undisturbed.

## Verdict: READY

Every testable check passes. Before production traffic, exercise item 4 with
a real user session during soak (sign in, read own tasks, confirm cross-user
404s) — the one check this read-only exercise could not perform.
