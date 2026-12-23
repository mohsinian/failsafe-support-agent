"""Database roles and the connection pool.

`DATABASE_URL` belongs to the owner of the database. Only app/setup_db.py uses
it as it is. The running app logs in as a restricted role, so row-level security
applies to everything it does.
"""

import base64
import hashlib
import hmac

from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg_pool import ConnectionPool

from app.config import settings

CUSTOMER_ROLE = "agent_customer"  # handles one customer's message
OPS_ROLE = "agent_ops"  # approvals, refund workers, admin

# Opened when the app starts, not on import, so tests can run without a database.
customer_pool: ConnectionPool | None = None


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


def open_pool() -> None:
    global customer_pool
    if settings.database_url:
        customer_pool = ConnectionPool(
            role_url(settings.database_url, CUSTOMER_ROLE),
            min_size=1,
            max_size=10,
            timeout=10,  # seconds to wait for a free connection before giving up
            open=True,
            # A hosted database can drop idle connections, so test each one before use.
            check=ConnectionPool.check_connection,
        )


def close_pool() -> None:
    global customer_pool
    if customer_pool is not None:
        customer_pool.close()
        customer_pool = None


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
