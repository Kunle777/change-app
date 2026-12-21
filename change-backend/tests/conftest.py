"""Pytest bootstrap for the backend suite.

Rate limiting defaults to in-process memory storage so the suite never
spends production Upstash Redis commands (the app otherwise falls back
to REDIS_URL) and never depends on Redis availability. Explicitly
setting RATE_LIMIT_STORAGE_URI overrides this default. Memory storage
still enforces limits; it only scopes them per process, so a
multi-replica deployment must keep a shared Redis store.
"""

import os

os.environ.setdefault("RATE_LIMIT_STORAGE_URI", "memory://")
