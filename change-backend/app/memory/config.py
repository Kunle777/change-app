import os

from app.db_config import load_database_environment


# Bind after the backend .env is loaded: the model must resolve identically
# no matter which entry point imports this module first. Binding the default
# before dotenv loads would mark every stored chunk as stale-model and
# re-embed the whole index on every run.
load_database_environment()

EMBEDDING_MODEL = (
    os.getenv("EMBEDDING_MODEL")
    or os.getenv("GEMINI_EMBEDDING_MODEL")
    or "gemini-embedding-2"
)
EMBEDDING_DIM = 768
