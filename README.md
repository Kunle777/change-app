# Elvyn — Make Progress Personal

Elvyn is a personal productivity and AI coaching companion for Android. It combines task management, frictionless Brain Dump capture, mood-aware check-ins, an activity streak, conversational memory, and a task-grounded AI coach with voice responses — built around one principle: **calm over crowded, action over administration, no shame.**

Elvyn is currently a personal daily driver distributed as an internal Android preview. It is not published to any app store.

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

## Product overview

Elvyn addresses four recurring problems: forgetting commitments, never checking in with yourself, procrastinating on hard tasks, and disorganized capture. Its core capabilities:

- **Tasks** — full CRUD with typed priority/status, due dates, reminders, recurrence, snooze ("Not now"), reschedule, soft-delete cancel, and user-initiated AI breakdown ("Make it easier"). Unscheduled tasks are first-class citizens, not leftovers.
- **Brain Dump** — instant, always-free capture. Saving never calls AI; a deterministic check flags possible tasks, and conversion is an explicit parse → review → convert flow that preserves the original.
- **Check-ins** — optional morning/evening mood (1–5), goals, and reflection. Never mandatory, never faked.
- **Activity streak** — consecutive days of genuine activity in the user's own timezone. A broken streak is neutral information, not punishment.
- **AI coach** — a scoped personal coach grounded in the user's own tasks and progress, with intent-based context retrieval and structured responses rendered natively.
- **Conversational memory** — consented, retrievable memory built from conversations, Brain Dumps, and check-ins (see [AI, memory and voice](#ai-memory-and-voice)).
- **Voice** — speech recognition for capture and server-side Gemini TTS (Kore voice) with automatic speaking for assistant replies.

Higher-risk capabilities (AI-driven task mutation, self-updating personality profiles, premium tiers, publishing) are deliberately deferred and not described here as shipped.

## Technology stack and architecture

| Layer | Technology | Responsibility |
|---|---|---|
| Mobile app | React Native + Expo SDK 57, TypeScript | All screens, navigation, local notifications, audio playback |
| API | FastAPI (async Python) | REST endpoints, auth, AI orchestration, TTS streaming |
| Database | Supabase PostgreSQL 17 + pgvector | Relational data, RLS enforcement, vector search |
| ORM / migrations | SQLAlchemy 2.0 async + Alembic | Models, transactions, schema versions |
| Auth | Supabase Auth | Identity; API verifies Supabase JWTs (ES256/JWKS) |
| Background jobs | Celery + Upstash Redis (`rediss://`) | Reminders, recurrence, outbox delivery, memory indexing |
| AI | Google Gemini (server-side only) | Chat, embeddings, TTS — keys never ship in the client |
| Hosting | Railway | API, Worker, and Beat services |
| Mobile builds | Expo EAS | Preview APK builds (`preview` profile) |

Elvyn is a **modular monolith**, not microservices: one FastAPI app with domain modules (`app/users/`, `app/tasks/`, `app/braindump/`, `app/checkins/`, `app/ai/`, `app/memory/`, `app/wins/`), each owning models, services, and routers. The Expo app talks to the API over HTTPS with a Supabase JWT; the API talks to PostgreSQL (restricted role) and Redis; Celery workers share the same codebase and database.

```text
Android app (Expo) ──HTTPS/JWT──▶ FastAPI API ──SQL──▶ Supabase PostgreSQL
        │                              │  ▲                  ▲
        │                         enqueue  │ poll             │
        │                              ▼  │                  │
        └───────── Expo push ◀── Celery Worker ◀── Celery Beat
                                    (Redis broker)
```

See [Backend deployment](#backend-deployment-railway) for the live services.

## Backend deployment (Railway)

Production API base URL:

```text
https://elvyn-api-production.up.railway.app
```

Three persistent Railway services (all run from `change-backend/`):

| Service | Responsibility | Start command |
|---|---|---|
| API | REST API, auth, AI, TTS streaming | `uvicorn main:app --host 0.0.0.0 --port $PORT` |
| Worker | Reminders, recurrence, outbox delivery, memory indexing | `celery -A celery_app.celery_app worker --loglevel=INFO --concurrency=2 --queues=celery` |
| Beat | Periodic schedule publishing | `celery -A celery_app.celery_app beat --loglevel=INFO` |

Health endpoints: `GET /health` (unauthenticated liveness, `{"status":"ok"}`), plus authenticated `GET /health/ready` and `GET /health/db`. API docs (`/docs`, `/openapi.json`) are disabled when `APP_ENV` is `production`, `staging`, or `hosted`.

Beat schedules (defined in `celery_app.py`): recurring-task generation hourly, overdue-event recording and outbox delivery every minute, memory-index sweep every 15 minutes. **Run exactly one Beat instance** — duplicate schedulers enqueue duplicate jobs.

> No secrets are documented here. See [Environment variables](#environment-variables) for names and purposes only.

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

The `preview` profile (`frontend/eas.json`) produces an installable APK (`buildType: apk`, internal distribution) with `EXPO_PUBLIC_API_URL=https://elvyn-api-production.up.railway.app` baked in at build time — no local server needed. Install the APK from the Expo build page (see [Download ELVYN for Android](#download-elvyn-for-android)); Android will ask to allow installs from the browser.

**Changing the API URL safely:** the single canonical source for builds is the profile `env` in `frontend/eas.json`, which overrides dashboard environments and `frontend/.env` at build time. Edit that one value; never hardcode URLs in screens or services, and keep `frontend/.env` on the LAN address for local development. The app refuses insecure (`http://`) URLs in preview/production builds and surfaces a configuration error instead of silently misbehaving.

**Native requirements:** this is an Expo managed project — EAS runs prebuild from config, so there is no checked-in `android/` project to edit. Audio playback needs no manifest permission; microphone access for voice capture is added automatically by the speech-recognition plugin. Android builds require `frontend/google-services.json` (present in the repo) for the configured Firebase plugins.

## AI, memory and voice

**Conversational memory.** With explicit consent (`personal_memory_enabled`), conversations, Brain Dumps, and check-ins are chunked, embedded, and stored in `memory_chunks` for retrieval-augmented chat. Retrieval filters by user and by the configured embedding model, so vectors from different models are never mixed in one result set. Disabling memory or AI processing stops indexing and retrieval; account deletion purges memory rows.

**Behavioural and reflective intelligence.** Task actions append to `task_events` via a transactional outbox (`task_event_outbox`), drained every minute by Celery — a failed event write never blocks the task action. The AI layer reads task context and memory snippets scoped to the current intent; it never receives a user's entire history, cannot touch financial data, and model-suggested actions always require user confirmation.

**Embeddings.** Model resolves from `EMBEDDING_MODEL`, then `GEMINI_EMBEDDING_MODEL`, defaulting to `gemini-embedding-2`. Production currently runs `gemini-embedding-001` at a fixed 768 dimensions (`EMBEDDING_DIM`, matching the `vector(768)` column). A 15-minute sweep automatically re-embeds chunks stamped with an older model (50 per pass), so model changes migrate without manual purges.

**Voice.** Assistant replies use server-side Gemini TTS, model `gemini-3.8-flash-lite-tts`, voice **Kore**. There is no device-TTS fallback and no second provider. Native clients fetch a short-lived encrypted stream ticket (`POST /api/ai/tts/stream-ticket`, consent- and rate-limit-gated) and play the progressive WAV stream (`GET /api/ai/tts/stream/{ticket}`) via `expo-audio`; web keeps the JSON/WAV endpoint (`POST /api/ai/tts`). TTS requests enforce authentication and AI-processing consent, and user text never appears in stream URLs.

**Speaking defaults.** Automatic speaking is **on by default** for new installs and can be turned off in settings; an explicit opt-out is persisted and always honoured. Text chat is unaffected by voice settings, and hands-free continuous conversation is deferred (not implemented).

**Honest limitation:** progressive TTS streaming is implemented and covered by backend and client unit tests, but **had not been verified on a physical Android device** at the time of writing — unit tests cannot prove Media3 plays the progressive stream correctly. Device verification is tracked as the next testing milestone.

## Security and privacy

- **Authentication:** Supabase Auth issues JWTs; the API verifies signatures via JWKS and binds every request to the token's user id. Protected routes return 401 without a valid token.
- **Authorization:** every data query is scoped to the authenticated user; UUIDs are treated as unguessable, never as authorization. Task references exposed to clients are opaque owner-bound digests.
- **Database:** the runtime uses the restricted `elvyn_app` role (no superuser, no RLS bypass); migrations use a separate owner connection. Row-Level Security is enabled and forced on user tables as defense-in-depth, verified against the live project.
- **Honest boundary:** RLS constrains what a connected role can read, but it does **not** protect against a compromised backend, a leaked owner credential, or a leaked service key. Application-level ownership checks remain the primary enforcement.
- **Consent:** AI processing (`ai_processing_enabled`) and personal memory (`personal_memory_enabled`) are separate explicit gates plus server-side entitlements; TTS and indexing refuse to run when consent is off.
- **Deletion:** account deletion removes the profile and user data transactionally and writes a tamper-evident tombstone; deleted accounts receive `410 Gone`, never silent re-creation.
- **Secrets:** Gemini keys, JWT secrets, and database passwords live only in backend environment configuration. The mobile app embeds only the public Supabase anon key and project URL, which are designed for client use.

## Setup and operations

Prerequisites: Python 3.12, Node.js 20+, a Supabase project, an Upstash Redis database, and a Gemini API key. All backend commands run from `change-backend/`; frontend commands from `frontend/`.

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

**Worker and Beat** (separate processes, after setting `REDIS_URL`):

```bash
celery -A celery_app.celery_app worker --loglevel=INFO --concurrency=2 --queues=celery
celery -A celery_app.celery_app beat --loglevel=INFO
```

On local Windows development, add `--pool=solo` to the worker command (prefork is unsupported there); production uses the configured pool. Never run two Beat instances.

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

PostgreSQL-backed tests deselect automatically without a live test database.

**Android preview build:**

```bash
eas build --platform android --profile preview
```

Requires EAS authentication (`eas whoami`) and the linked Expo project id in `frontend/app.json`.

### Environment variables

Names and purposes only — never commit values.

| Variable | Where | Purpose |
|---|---|---|
| `DATABASE_URL` | Backend | Restricted runtime PostgreSQL connection (`elvyn_app`) |
| `SUPABASE_DB_URL` | Backend | Owner connection, used only by Alembic migrations |
| `SUPABASE_URL` | Backend | Supabase project URL for JWKS verification |
| `SUPABASE_JWT_SECRET` | Backend | HS256 fallback for local token verification |
| `SUPABASE_SERVICE_ROLE_KEY` | Backend (optional) | Supabase Auth admin deletion on account removal |
| `REDIS_URL` / `RATE_LIMIT_STORAGE_URI` | Backend | Upstash Redis broker (`rediss://`) and rate limiting |
| `GEMINI_API_KEY` | Backend | Server-side Gemini access (chat, TTS, embeddings) |
| `GEMINI_MODEL` | Backend | Chat/generation model name |
| `EMBEDDING_MODEL` / `GEMINI_EMBEDDING_MODEL` | Backend | Embedding model (first set wins); 768-dim output |
| `MEMORY_MIN_SIMILARITY` | Backend | Retrieval similarity threshold (default 0.55) |
| `APP_ENV` | Backend | `production`/`staging`/`hosted` disables API docs |
| `CORS_EXTRA_ORIGINS` | Backend | Extra allowed web origins (comma-separated; never `*`) |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT`, `DB_POOL_RECYCLE` | Backend | SQLAlchemy pool tuning (defaults 3/1/10s/300s) |
| `EXPO_PUBLIC_API_URL` | Frontend | API base URL (build-time; `eas.json` for builds, `.env` for local dev) |
| `EXPO_PUBLIC_APP_ENV` | Frontend | `development` / `preview` / `production` behavior switch |
| `EXPO_PUBLIC_SUPABASE_URL`, `EXPO_PUBLIC_SUPABASE_ANON_KEY` | Frontend | Public Supabase client configuration |

## Project structure

```text
change-app/
├── README.md                    # This file
├── README_change.md             # Historical session notes (feature work log)
├── README_CHANGES.md            # Historical session notes (older workspace state)
├── docs/images/                 # README assets (Android preview QR code)
├── change-backend/
│   ├── main.py                  # FastAPI app, CORS, health routes, middleware
│   ├── celery_app.py            # Celery app, broker config, Beat schedule
│   ├── app/                     # Domain modules: users, tasks, braindump,
│   │                            # checkins, ai, memory, wins (+ shared db/auth)
│   ├── alembic/                 # Migrations (head via `alembic current`)
│   ├── tests/                   # Backend test suite (pytest)
│   ├── scripts/                 # Diagnostics (e.g. retrieval checks)
│   └── docs/                    # Security assessments and verification reports
└── frontend/
    ├── app.json                 # Expo config (plugins, permissions, EAS project)
    ├── eas.json                 # Build profiles (preview APK → Railway backend)
    ├── screens/ services/ components/ navigation/ utils/ theme/
    └── google-services.json     # Android Firebase config (required to build)
```

## Troubleshooting

- **App shows an API configuration error on launch:** the build's `EXPO_PUBLIC_API_URL` is missing or insecure. Preview/production builds require an `https://` URL from the `eas.json` profile env; check it with `node -e "console.log(require('./eas.json').build.preview.env.EXPO_PUBLIC_API_URL)"`.
- **Physical device can't reach local backend:** run uvicorn with `--host 0.0.0.0` and set `frontend/.env` to the machine's current LAN IP (it changes between networks).
- **`/docs` visible on a hosted API:** `APP_ENV` is not set to `production`/`staging`/`hosted` on that service.
- **Duplicate scheduled jobs:** more than one Beat instance is running — scale Beat to exactly one replica.
- **Memory search returns nothing after a model change:** chunks stamped with the old model are excluded until the 15-minute sweep re-embeds them; check `embedding_model` distribution in `memory_chunks`.
- **Celery `Event loop is closed`:** fixed by the loop-aware Gemini client lifecycle — ensure the worker runs code including that fix.
- **`expo doctor` version-drift warnings:** pre-existing advisory findings (nested patch duplicates, Hermes/expo minor advisories); the preview APK builds with them, but align versions deliberately before release builds.

## Further documentation

- `README_change.md` / `README_CHANGES.md` — historical working notes from earlier sessions. Useful context, but they describe past workspace states; this README is authoritative for current behavior.
- `change-backend/docs/` — restricted-role security assessment, live verification reports, and migration notes.
- `change-backend/docs/production-deployment.md` — service topology and operations reference.

## Verification status

Honestly stated as of the latest preview build: backend (556 tests) and frontend (422 tests) suites pass; Railway API/Worker/Beat verified alive with read-only checks; the embedding fleet migrated to `gemini-embedding-001` via the automatic sweep. **Not yet done:** physical-device verification of progressive TTS playback, and dashboard confirmation that Railway runs the latest commit. Features above marked as deferred (hands-free conversation, premium tiers, publishing) are not implemented.
