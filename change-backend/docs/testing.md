# Backend testing

The ordinary backend suite is database-independent and does not require a
PostgreSQL service or a disposable database:

```text
python -m pytest -q
```

PostgreSQL concurrency, memory, and RLS integration tests are marked
`postgres_integration` and excluded from the ordinary suite. They remain
available for manual runs against an explicitly configured, isolated test
database:

```text
python -m pytest -m postgres_integration -q
```

The optional tests use `PHASE6_TEST_DATABASE_URL`,
`MEMORY_TEST_DATABASE_URL`, and `RLS_TEST_DATABASE_URL`. They perform database
writes and must never target the live or a shared database. If those URLs are
not configured, the tests skip. Mocked tests in the ordinary suite do not
verify PostgreSQL locking, concurrency, or row-level security behavior.
