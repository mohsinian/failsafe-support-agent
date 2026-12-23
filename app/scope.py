"""The only way to read or change data while handling a customer's message.

A `CustomerScope` is built from the message envelope (brand and sender), never
from the message text or from the model. Opening a session ties one database
transaction to that customer. The database enforces it with row-level security,
and the queries here filter by it too, so a mistake in one layer is caught by
the other.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date

from psycopg import Connection
from psycopg.rows import dict_row

from app import db
from app.orders_cleaner import Order
from app.phone import normalise_phone
from app.policies import Policy, policy_in_force


@dataclass(frozen=True)
class CustomerScope:
    tenant: str
    phone: str  # canonical form

    @classmethod
    def from_envelope(cls, tenant: str, sender: str) -> "CustomerScope | None":
        """None if the sender is not a phone number, so can own no orders."""
        phone = normalise_phone(sender)
        return cls(tenant, phone) if phone else None


@dataclass(frozen=True)
class StoredOrder(Order):
    address: str | None = None
    cancelled_by_event: str | None = None


class CustomerSession:
    """One transaction, limited to one customer of one brand."""

    def __init__(self, conn: Connection, scope: CustomerScope):
        self.conn = conn
        self.scope = scope

    def orders(self) -> list[StoredOrder]:
        return self._select("", ())

    def order(self, order_id: str) -> StoredOrder | None:
        """None both for another customer's order and for one that does not exist."""
        found = self._select("AND order_id = %s", (order_id,))
        return found[0] if found else None

    def policy(self, day: date) -> Policy | None:
        return policy_in_force(self.conn, self.scope.tenant, day)

    def _select(self, extra: str, values: tuple) -> list[StoredOrder]:
        # `extra` is only ever a fixed string from this class, never input.
        query = f"SELECT * FROM orders WHERE tenant = %s AND phone = %s {extra} ORDER BY order_id"
        with self.conn.cursor(row_factory=dict_row) as cursor:
            rows = cursor.execute(query, (self.scope.tenant, self.scope.phone, *values)).fetchall()
        return [StoredOrder(**{**row, "review_reasons": tuple(row["review_reasons"])}) for row in rows]


@contextmanager
def customer_session(scope: CustomerScope) -> Iterator[CustomerSession]:
    """Commits when the block ends; rolls back if it raises."""
    if db.customer_pool is None:
        raise RuntimeError("No database is configured")
    with db.customer_pool.connection() as conn, conn.transaction():
        # `true` makes the settings last only for this transaction. The pool
        # reuses connections, so a longer-lived setting would reach the next customer.
        conn.execute(
            "SELECT set_config('app.tenant', %s, true), set_config('app.phone', %s, true)",
            (scope.tenant, scope.phone),
        )
        yield CustomerSession(conn, scope)
