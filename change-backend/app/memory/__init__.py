# Canonical embedding configuration lives in app.memory.config; this
# re-export exists only so `app.memory.EMBEDDING_MODEL` cannot drift
# from it. Do not define a second lookup here: config honours both
# EMBEDDING_MODEL and GEMINI_EMBEDDING_MODEL environment variables.
from app.memory.config import EMBEDDING_DIM, EMBEDDING_MODEL

__all__ = ["EMBEDDING_DIM", "EMBEDDING_MODEL"]
