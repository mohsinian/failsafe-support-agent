"""Database roles and the connection pools.

`DATABASE_URL` belongs to the owner of the database. Only app/setup_db.py uses
it as it is. The running app logs in as one of two restricted roles, so
row-level security applies to everything it does.
"""

import base64
import hashlib
import hmac
from collections.abc import Iterator
from contextlib import contextmanager

from psycopg import Connection
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import settings

CUSTOMER_ROLE = "agent_customer"  # handles one customer's message
OPS_ROLE = "agent_ops"  # approvals, refund workers, admin

# Opened when the app starts, not on import, so tests can run without a database.
# One pool per role: code handling a message cannot pick up the wider role by accident.
customer_pool: ConnectionPool | None = None
ops_pool: ConnectionPool | None = None


def role_password(owner_url: str, role: str) -> str:
    """A role's password, derived from the owner's, so there is no extra secret to store.

    Whoever knows the owner's password can work these out, which gives them
    nothing: the owner can already do everything.
    """
    owner_password = conninfo_to_dict(owner_url).get("password")
    if not owner_password:
        raise ValueError("DATABASE_URL must contain a password")
    digest = hmac.new(str(owner_password).encode(), role.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def role_url(owner_url: str, role: str) -> str:
    """The same database, logged in as `role`."""
    return make_conninfo(owner_url, user=role, password=role_password(owner_url, role))


def _pool(role: str, **connection_options) -> ConnectionPool:
    return ConnectionPool(
        role_url(settings.database_url, role),
        min_size=1,
        max_size=10,
        timeout=10,  # seconds to wait for a free connection before giving up
        open=True,
        kwargs=connection_options,
        # A hosted database can drop idle connections, so test each one before use.
        check=ConnectionPool.check_connection,
    )


def open_pool() -> None:
    global customer_pool, ops_pool
    if settings.database_url:
        customer_pool = _pool(CUSTOMER_ROLE)
        ops_pool = _pool(OPS_ROLE, row_factory=dict_row)  # rows come back as dicts


def close_pool() -> None:
    global customer_pool, ops_pool
    for pool in (customer_pool, ops_pool):
        if pool is not None:
            pool.close()
    customer_pool = ops_pool = None


@contextmanager
def ops_session() -> Iterator[Connection]:
    """One transaction as the operations role. Commits at the end; rolls back on an error."""
    if ops_pool is None:
        raise RuntimeError("No database is configured")
    with ops_pool.connection() as conn, conn.transaction():
        yield conn


def database_status() -> str:
    """Return "ok", "down" or "not_configured"."""
    if customer_pool is None:
        return "not_configured"
    try:
        with customer_pool.connection(timeout=3) as conn:
            # Also proves the role can log in and the tables exist. No customer
            # is set, so row-level security returns nothing.
            conn.execute("SELECT 1 FROM orders LIMIT 1")
    except Exception:
        return "down"
    return "ok"
