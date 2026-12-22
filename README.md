# ELVYN — Make Progress Personal

ELVYN is an AI-powered personal productivity and progress coach. It helps people organize their responsibilities, understand their patterns, reflect on their progress, and take meaningful action — through conversation, not configuration.

It is more than a conventional chatbot or task manager. Tasks, Brain Dumps, check-ins, memory, and voice form one loop: capture anything in seconds, let ELVYN ground its coaching in your actual records, and act on structured proposals you confirm before anything changes.

Elvyn addresses four recurring problems: forgetting commitments, never checking in with yourself, procrastinating on hard tasks, and disorganized capture. Its product philosophy is **calm over crowded, action over administration, no shame**: unscheduled tasks are first-class citizens, streaks and check-ins are neutral information, and nothing the AI suggests happens without your confirmation.

*Built by AbdulRazaq (KunleTech).*

## Download ELVYN for Android

Try the latest Android preview build.

[**Download ELVYN Android Preview APK**](https://expo.dev/accounts/kunlex/projects/change/builds/2d0285f9-3e72-4f90-9310-6b164ddd25e5)

Scan the QR code to access the build:

<p align="center">
  <img src="docs/images/elvyn-android-preview-qr.png" alt="QR code linking to the ELVYN Android preview build on Expo" width="220" />
  <br />
  <em>Scan to access the ELVYN Android preview build.</em>
</p>

> The preview APK talks to the hosted Railway backend. No local server is needed to try it.

## Core features

- **AI conversational coaching** — a scoped personal coach grounded in your own tasks and progress, with intent-based context retrieval and structured responses rendered natively.
- **Intelligent task management** — full CRUD with typed priority/status, snooze ("Not now"), reschedule, soft-delete cancel, and user-initiated AI breakdown ("Make it easier").
- **Natural-language task creation and editing** — create, retime, reprioritize, and complete tasks from chat ("Remind me to call mum tomorrow at 2pm"); corrections merge into the open proposal instead of starting over.
- **Recurring tasks, deadlines, and reminders** — weekly/multi-day/biweekly series with immediate occurrence visibility, explicit or 30-minute-default reminders, and overdue tracking.
- **Brain Dumps and Check-ins** — instant always-free capture (saving never calls AI; conversion is an explicit parse → review → convert flow), plus optional morning/evening mood, goals, and reflection.
- **Activity streak** — consecutive days of genuine activity in your own timezone; a broken streak is neutral information, not punishment.
- **Conversational memory and contextual retrieval** — consented, retrievable memory built from conversations, Brain Dumps, and check-ins, cited per answer.
- **Calendar integration** — two-way date views in-app plus optional sync of tasks to the device calendar.
- **Voice responses** — server-side Gemini TTS in the Kore voice, with automatic read-aloud you can switch off.
- **Local notifications** — device-owned reminders scheduled at save time; they fire offline with no server involved.

Higher-risk capabilities (self-updating personality profiles, premium tiers, publishing) are deliberately deferred and not described here as shipped.

## Technology stack

| Layer | Technology | Responsibility |
|---|---|---|
| Mobile app | React Native 0.86 + Expo SDK 57, TypeScript ~6.0 | All screens, navigation, local notifications, audio playback |
| API | FastAPI 0.139 (async Python 3.12) | REST endpoints, auth, AI orchestration, TTS streaming |
| Database | Supabase PostgreSQL + pgvector 0.5.1 | Relational data, RLS enforcement, vector search |
| ORM / migrations | SQLAlchemy 2.0 + Alembic | Models, transactions, schema versions |
| Auth | Supabase Auth | Identity; API verifies Supabase JWTs (JWKS, HS256 fallback) |
| Background jobs | Unified maintenance runner on Railway Cron (hourly) | Memory indexing, recurrence, overdue events, outbox delivery |
| AI | Google Gemini server-side (`google-genai` 2.19) | Chat, embeddings, TTS — keys never ship in the client |
| Rate limiting | SlowAPI (in-process memory by default) | Per-endpoint request limits, Redis-independent |
| Hosting | Railway | API service + scheduled Cron service |
| Mobile builds | Expo EAS | Preview APK builds (`preview` profile) |

## Architecture

Elvyn is a **modular monolith**, not microservices: one FastAPI app with domain modules (`app/users/`, `app/tasks/`, `app/braindump/`, `app/checkins/`, `app/ai/`, `app/memory/`, `app/wins/`), each owning models, services, and routers. The Expo app talks to the API over HTTPS with a Supabase JWT; the API talks to PostgreSQL under a restricted role. A short-lived hourly runner executes the four maintenance operations and exits; there is no worker/queue architecture.

```mermaid
flowchart LR
    App[Android app<br/>Expo] -- HTTPS + JWT --> API[FastAPI API<br/>REST + AI orchestration + TTS]
    API -- SQL restricted role --> DB[(Supabase PostgreSQL<br/>+ pgvector + RLS)]
    Cron[Railway Cron<br/>hourly runner] -- SQL restricted role --> DB
    API -- server-side only --> Gemini[Google Gemini<br/>chat + embeddings + TTS]
    Cron -- server-side only --> Gemini
    App -- on-device --> Local[Local notifications<br/>+ calendar sync]
```

See [Backend deployment](#backend-deployment-railway) for the live services.

## Backend deployment (Railway)

Production API base URL:

```text
https://elvyn-api-production.up.railway.app
```

One persistent service plus one schedule (both run from `change-backend/`):

| Service | Responsibility | Command |
|---|---|---|
| API | REST API, auth, AI, TTS streaming | `uvicorn main:app --host 0.0.0.0 --port $PORT` |
| Cron (`0 * * * *`) | Memory indexing, recurring-task generation, overdue events, outbox delivery | `python -m app.maintenance_runner` |

Health endpoints: `GET /health` (unauthenticated liveness, `{"status":"ok"}`), plus authenticated `GET /health/ready` and `GET /health/db`. API docs (`/docs`, `/openapi.json`) are disabled when `APP_ENV` is `production`, `staging`, or `hosted`.

The runner executes its four operations with independent commits — one operation's failure never rolls back the others — prints one JSON result line, and exits. Overlapping executions serialize on a session-level PostgreSQL advisory lock; a run that finds the lock held exits `0` with `skipped_locked` instead of duplicating work. Full settings and log reading: `docs/maintenance-runner-cron.md`.

> No secrets are documented here. See [Environment variables](#environment-variables) for names and purposes only.

## AI architecture

- **Intent interpretation.** Chat messages route through an intent router and tool policy: task actions go to deterministic tools, coaching questions assemble scored context (tasks, memories, behavior), and out-of-scope requests load nothing.
- **Deterministic task/date handling.** Dates, times, and reminders validate against the message text, not model confidence: a deterministic Lagos-timezone parser resolves expressions, cue checks reject invented clocks, and explicit reminder times are never shifted.
- **Pending-action confirmation lifecycle.** Model-suggested mutations stage as `pending` proposals, shown as confirmation cards. Corrections merge into the open proposal (replaced rows record `superseded`, never rejection wording); missing details persist as drafts the follow-up completes. Nothing executes before Yes; rejections, cancellations, and expiry are distinct terminal states, and double taps stay idempotent.
- **Memory retrieval and source attribution.** Retrieval filters by user and embedding model, and source cards appear only for records the answer actually cites — unrelated history never surfaces as "From your entries".
- **Gemini TTS.** Model `gemini-3.8-flash-lite-tts`, voice **Kore**, on unary and streaming paths. Native clients fetch a short-lived encrypted stream ticket (`POST /api/ai/tts/stream-ticket`, consent- and rate-limit-gated) and play the progressive WAV stream (`GET /api/ai/tts/stream/{ticket}`); there is no device-TTS fallback and no second provider.
- **Consent and privacy boundaries.** AI processing (`ai_processing_enabled`) and personal memory (`personal_memory_enabled`) are separate explicit gates; TTS and indexing refuse to run when consent is off. Retrieved records enter the prompt marked as untrusted reference data with numeric citations.

**Speaking defaults.** Automatic speaking is **on by default** for new installs and can be turned off in Voice settings; an explicit opt-out is persisted and always honoured. Text chat is unaffected by voice settings, and hands-free continuous conversation is deferred (not implemented).

**Honest limitation:** progressive TTS streaming is implemented and covered by backend and client unit tests, but **had not been verified on a physical Android device** at the time of writing — unit tests cannot prove Media3 plays the progressive stream correctly. Device verification is tracked as the next testing milestone.

## Memory and embeddings

With explicit consent (`personal_memory_enabled`), conversations, Brain Dumps, and check-ins are chunked, embedded, and stored in `memory_chunks` for retrieval-augmented chat. Retrieval filters by user and by the configured embedding model, so vectors from different models are never mixed in one result set. Disabling memory or AI processing stops indexing and retrieval; account deletion purges memory rows.

Task actions append to `task_events` via a transactional outbox (`task_event_outbox`), drained hourly by the maintenance runner — a failed event write never blocks the task action.

**Embeddings.** Model resolves from `EMBEDDING_MODEL`, then `GEMINI_EMBEDDING_MODEL`, defaulting to `gemini-embedding-2`. Production currently runs `gemini-embedding-001` at a fixed 768 dimensions (`EMBEDDING_DIM`, matching the `vector(768)` column). The hourly sweep automatically re-embeds chunks stamped with an older model (50 per source kind), so model changes migrate without manual purges.

## Android development and builds

**Local development** (from `frontend/`):

```bash
npm install
npm start
```

Local builds read the API URL from `frontend/.env` (`EXPO_PUBLIC_API_URL`), which points at a LAN dev server (for example `http://<your-lan-ip>:8000`). Run the backend with `uvicorn main:app --host 0.0.0.0 --port 8000` from `change-backend/` so a physical device on the same network can reach it.

**Preview APK** (from `frontend/`):

```bash
eas build --platform android --profile preview
```

The `preview` profile (root `eas.json`) produces an installable APK (internal distribution) talking to the hosted Railway backend — no local server needed. Install the APK from the Expo build page (see [Download ELVYN for Android](#download-elvyn-for-android)); Android will ask to allow installs from the browser.

**Changing the API URL safely:** build-time values come from the EAS environment configuration for the profile in use (see `frontend/.env.example`); never hardcode URLs in screens or services, and keep `frontend/.env` on the LAN address for local development. The app refuses insecure (`http://`) or LAN URLs in preview/production builds and surfaces a configuration error instead of silently misbehaving.

**Native requirements:** this is an Expo managed project — EAS runs prebuild from config, so there is no checked-in `android/` project to edit. Audio playback needs no manifest permission; microphone access for voice capture is added automatically by the speech-recognition plugin. Android builds require `frontend/google-services.json` (present in the repo) for the configured Firebase plugins.

## Security and privacy

- **Authentication:** Supabase Auth issues JWTs; the API verifies signatures via JWKS (HS256 fallback for local setups) and binds every request to the token's user id. Protected routes return 401 without a valid token.
- **Authorization:** every data query is scoped to the authenticated user; UUIDs are treated as unguessable, never as authorization. Task references exposed to clients are opaque owner-bound digests.
- **Database:** the runtime uses the restricted `elvyn_app` role (no superuser, no RLS bypass); migrations use a separate owner connection. Row-Level Security is enabled and forced on user tables as defense-in-depth, verified by a restricted-role test suite.
- **Honest boundary:** RLS constrains what a connected role can read, but it does **not** protect against a compromised backend, a leaked owner credential, or a leaked service key. Application-level ownership checks remain the primary enforcement.
- **Consent:** AI processing (`ai_processing_enabled`) and personal memory (`personal_memory_enabled`) are separate explicit gates plus server-side entitlements; TTS and indexing refuse to run when consent is off.
- **Deletion:** account deletion removes the profile and user data transactionally and writes a tamper-evident tombstone; deleted accounts receive `410 Gone`, never silent re-creation.
- **Secrets:** Gemini keys, JWT secrets, and database passwords live only in backend environment configuration. The mobile app embeds only the public Supabase anon key and project URL, which are designed for client use.

## Setup and operations

Prerequisites: Python 3.12, Node.js 20+, a Supabase project, and a Gemini API key. All backend commands run from `change-backend/`; frontend commands from `frontend/`.

**Backend:**

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt   # Windows
# .venv/bin/python -m pip install -r requirements.txt     # macOS/Linux
```

Create `change-backend/.env` (see variables below), then apply migrations and start the API:

```bash
alembic upgrade head
uvicorn main:app --host 0.0.0.0 --port 8000
```

**Maintenance runner** (same environment as the API, plus optional batch limits):

```bash
python -m app.maintenance_runner
```

This runs the four hourly operations once and exits. In production it runs as a Railway Cron service (`0 * * * *`); locally it needs the same `DATABASE_URL` and `GEMINI_API_KEY` as the API. There is no worker, queue, or broker to run.

**Frontend:**

```bash
npm install
npm start        # Expo dev server
npm test         # Jest suite
npm run typecheck  # tsc --noEmit
```

**Backend tests:**

```bash
python -m pytest tests -q
```

PostgreSQL-backed tests deselect automatically without a live test database; see the suite docstrings for the disposable-database URLs that enable them.

**Android preview build:**

```bash
eas build --platform android --profile preview
```

Requires EAS authentication (`eas whoami`) and the linked Expo project id in `frontend/app.json`.

### Environment variables

Names and purposes only — never commit values.

Backend API:

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Restricted runtime PostgreSQL connection (`elvyn_app`) |
| `SUPABASE_DB_URL` | Owner connection, used only by Alembic migrations |
| `SUPABASE_URL` | Supabase project URL for JWKS verification |
| `SUPABASE_JWT_SECRET` | HS256 fallback for local token verification |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase Auth admin deletion on account removal (optional) |
| `RATE_LIMIT_STORAGE_URI` | Rate-limit store (`memory://`; API needs no Redis) |
| `GEMINI_API_KEY` | Server-side Gemini access (chat, TTS, embeddings) |
| `GEMINI_MODEL` | Chat/generation model name |
| `EMBEDDING_MODEL` / `GEMINI_EMBEDDING_MODEL` | Embedding model (first set wins); 768-dim output |
| `MEMORY_MIN_SIMILARITY` | Retrieval similarity threshold (default 0.55) |
| `APP_ENV` | `production`/`staging`/`hosted` disables API docs |
| `CORS_EXTRA_ORIGINS` | Extra allowed web origins (comma-separated; never `*`) |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT`, `DB_POOL_RECYCLE` | SQLAlchemy pool tuning (defaults 3/1/10s/300s) |

Maintenance runner (same process environment as the API):

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Same restricted runtime connection as the API |
| `GEMINI_API_KEY` | Embeddings for the memory sweep |
| `SWEEP_LIMIT` | Memory batch size per source kind, 1–1000 (default 50) |
| `OUTBOX_LIMIT` | Outbox batch size, 1–1000 (default 100) |

Frontend (build-time `EXPO_PUBLIC_*`):

| Variable | Purpose |
|---|---|
| `EXPO_PUBLIC_API_URL` | API base URL (EAS environment for builds, `.env` for local dev) |
| `EXPO_PUBLIC_APP_ENV` | `development` / `preview` / `production` behavior switch |
| `EXPO_PUBLIC_SUPABASE_URL`, `EXPO_PUBLIC_SUPABASE_ANON_KEY` | Public Supabase client configuration |

## Project structure

```text
change-app/
├── README.md                    # This file
├── README_change.md             # Historical session notes (feature work log)
├── README_CHANGES.md            # Historical session notes (older workspace state)
├── eas.json                     # EAS build profiles (root)
├── docs/                        # Cron runbook, README assets
├── change-backend/
│   ├── main.py                  # FastAPI app, CORS, health routes, middleware
│   ├── app/                     # Domain modules: users, tasks, braindump,
│   │                            # checkins, ai, memory, wins (+ shared db/auth)
│   ├── app/maintenance_runner.py # Hourly unified runner (Cron entry point)
│   ├── alembic/                 # Migrations (head via `alembic current`)
│   ├── tests/                   # Backend test suite (pytest)
│   ├── scripts/                 # Diagnostics (e.g. retrieval checks)
│   └── docs/                    # Security assessments and verification reports
└── frontend/
    ├── app.json                 # Expo config (plugins, permissions, EAS project)
    ├── screens/ services/ components/ navigation/ utils/ theme/
    └── google-services.json     # Android Firebase config (required to build)
```

## Testing

Verified commands and latest known results from the 22 December 2026 verification (a snapshot, not a guarantee for future revisions):

| Suite | Command (from `frontend/` / `change-backend/`) | Result |
|---|---|---|
| Backend | `python -m pytest tests -q` | 785 passing |
| Backend (PostgreSQL) | per-file with disposable test URLs | RLS 10, runner 10, memory 7, series 9 |
| Frontend | `npm test` | 452 passing, 37 suites |
| TypeScript | `npm run typecheck` | clean |

The PostgreSQL suites must run one file per process (each rebinds the test engine); see the header of each `test_*_postgres.py` file for its disposable-database URL.

## Project status

ELVYN is an actively developed MVP, currently distributed as an internal Android preview. It is not on the Play Store and has no public production release. Device verification (notifications, TTS playback, voice capture) and live-model acceptance remain the next testing milestones before any wider release.

## Troubleshooting

- **App shows an API configuration error on launch:** the build's `EXPO_PUBLIC_API_URL` is missing or insecure. Preview/production builds require a public `https://` URL from the EAS environment configuration for the profile in use.
- **Physical device can't reach local backend:** run uvicorn with `--host 0.0.0.0` and set `frontend/.env` to the machine's current LAN IP (it changes between networks).
- **`/docs` visible on a hosted API:** `APP_ENV` is not set to `production`/`staging`/`hosted` on that service.
- **Memory search returns nothing after a model change:** chunks stamped with the old model are excluded until the hourly sweep re-embeds them; check `embedding_model` distribution in `memory_chunks`.
- **A Cron tick reports `partial`:** read the failing operation's `error` on the JSON line, then stderr around the same timestamp; see `docs/maintenance-runner-cron.md`.

## Further documentation

- `README_change.md` / `README_CHANGES.md` — historical working notes from earlier sessions. Useful context, but they describe past workspace states; this README is authoritative for current behavior.
- `change-backend/docs/` — restricted-role security assessment, live verification reports, and migration notes.
- `change-backend/docs/production-deployment.md` — service topology and operations reference.
- `docs/maintenance-runner-cron.md` — Cron settings, exit codes, and log reading.
- `NOTIFICATIONS.md` — local-notification design and device test plan (note: its Celery/Beat/Firebase-remote sections describe the retired architecture).
