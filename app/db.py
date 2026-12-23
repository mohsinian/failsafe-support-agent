"""Postgres connection pool."""

from psycopg_pool import ConnectionPool

from app.config import settings

# Opened when the app starts, not on import, so tests can run without a database.
pool: ConnectionPool | None = None


def open_pool() -> None:
    global pool
    if settings.database_url:
        pool = ConnectionPool(
            settings.database_url,
            min_size=1,
            max_size=10,
            open=True,
            # A hosted database can drop idle connections, so test each one before use.
            check=ConnectionPool.check_connection,
        )


def close_pool() -> None:
    global pool
    if pool is not None:
        pool.close()
        pool = None


def database_status() -> str:
    """Return "ok", "down" or "not_configured"."""
    if pool is None:
        return "not_configured"
    try:
        with pool.connection(timeout=3) as conn:
            conn.execute("SELECT 1")
    except Exception:
        return "down"
    return "ok"
