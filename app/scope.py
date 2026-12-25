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
from psycopg.types.json import Jsonb

from app import db
from app.orders_cleaner import Order
from app.phone import normalise_phone
from app.policies import Policy, policy_in_force
from app.schemas import Event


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
        self.who = (scope.tenant, scope.phone)

    # Orders and policy

    def orders(self) -> list[StoredOrder]:
        return self._select("", ())

    def order(self, order_id: str) -> StoredOrder | None:
        """None both for another customer's order and for one that does not exist."""
        found = self._select("AND order_id = %s", (order_id,))
        return found[0] if found else None

    def policy(self, day: date) -> Policy | None:
        return policy_in_force(self.conn, self.scope.tenant, day)

    def cancel_order(self, order_id: str, event_id: str) -> None:
        self.conn.execute(
            "UPDATE orders SET status = 'cancelled', cancelled_by_event = %s "
            "WHERE tenant = %s AND phone = %s AND order_id = %s",
            (event_id, *self.who, order_id),
        )

    def set_address(self, order_id: str, address: str) -> None:
        self.conn.execute(
            "UPDATE orders SET address = %s WHERE tenant = %s AND phone = %s AND order_id = %s",
            (address, *self.who, order_id),
        )

    # Refunds, handovers, audit

    def refunds(self) -> dict[str, str]:
        """Order number to refund state, for this customer's orders."""
        rows = self.conn.execute(
            "SELECT order_id, state FROM refunds WHERE tenant = %s", (self.scope.tenant,)
        ).fetchall()
        return dict(rows)

    def add_refund(
        self, order_id: str, amount_bdt: int, state: str, reason: str,
        policy_version: int | None, event_id: str, needs_photo: bool = False,
    ) -> int:
        """Create the refund and return its number."""
        # One key per order: the provider sees the same one on every attempt.
        key = f"refund:{self.scope.tenant}:{order_id}"
        (refund_id,) = self.conn.execute(
            "INSERT INTO refunds (tenant, order_id, amount_bdt, state, reason, "
            "idempotency_key, policy_version, event_id, needs_photo) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (self.scope.tenant, order_id, amount_bdt, state, reason, key, policy_version, event_id,
             needs_photo),
        ).fetchone()
        return refund_id

    # Photos: a customer can add one to their own order and count them, never read one.

    def photo_counts(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT order_id, count(*) FROM photos WHERE tenant = %s GROUP BY order_id",
            (self.scope.tenant,),
        ).fetchall()
        return dict(rows)

    def add_photo(
        self, order_id: str, event_id: str, jpeg: bytes, sha256: str,
        verdict: dict | None, checked_by: str | None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO photos (tenant, order_id, event_id, picture, sha256, verdict, checked_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (self.scope.tenant, order_id, event_id, jpeg, sha256,
             Jsonb(verdict) if verdict else None, checked_by),
        )

    def add_handover(self, event_id: str, reason: str) -> None:
        self.conn.execute(
            "INSERT INTO handovers (tenant, phone, event_id, reason) VALUES (%s, %s, %s, %s)",
            (*self.who, event_id, reason),
        )

    def audit(
        self, event_id: str, action: str, outcome: str, inputs: dict,
        policy_version: int | None, refund_id: int | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO audit_log (tenant, event_id, refund_id, actor, action, inputs, outcome, "
            "policy_version) VALUES (%s, %s, %s, 'agent', %s, %s, %s, %s)",
            (self.scope.tenant, event_id, refund_id, action, Jsonb(inputs), outcome, policy_version),
        )

    def add_model_calls(self, event_id: str, calls: list) -> None:
        """Record what each request to a model cost (app/llm.py)."""
        with self.conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO llm_calls (tenant, event_id, provider, model, input_tokens, "
                "output_tokens, cost_usd, latency_ms, result) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (self.scope.tenant, event_id, c.provider, c.model, c.input_tokens,
                     c.output_tokens, c.cost_usd, c.latency_ms, c.result)
                    for c in calls
                ],
            )

    # Messages: duplicates and ordering

    def claim_event(self, event: Event, lease_seconds: int) -> bool:
        """True if this request now owns the event: it is new, or its lease ran out."""
        new = self.conn.execute(
            """
            INSERT INTO events (tenant, event_id, phone, seq, sent_at, text, has_file, lease_until)
            VALUES (%s, %s, %s, %s, %s, %s, %s, now() + make_interval(secs => %s))
            ON CONFLICT (tenant, event_id) DO NOTHING
            RETURNING event_id
            """,
            (self.scope.tenant, event.event_id, self.scope.phone, event.seq,
             event.sent_at, event.text, bool(event.audio or event.image), lease_seconds),
        ).fetchone()
        if new:
            return True
        abandoned = self.conn.execute(
            """
            UPDATE events SET lease_until = now() + make_interval(secs => %s)
            WHERE tenant = %s AND phone = %s AND event_id = %s
              AND state = 'processing' AND lease_until < now()
            RETURNING event_id
            """,
            (lease_seconds, *self.who, event.event_id),
        ).fetchone()
        return abandoned is not None

    def sent_lately(self) -> tuple[int, int, int]:
        """This customer's messages: in the last ten minutes, those of them with a
        voice or photo file, and in the last 24 hours."""
        return self.conn.execute(
            "SELECT count(*) FILTER (WHERE received_at > now() - interval '10 minutes'), "
            "count(*) FILTER (WHERE has_file AND received_at > now() - interval '10 minutes'), "
            "count(*) FROM events WHERE tenant = %s AND phone = %s "
            "AND received_at > now() - interval '24 hours'",
            self.who,
        ).fetchone()

    def off_topic_lately(self) -> int:
        """This customer's messages in the last hour that were not about the shop."""
        (count,) = self.conn.execute(
            "SELECT count(*) FROM events WHERE tenant = %s AND phone = %s "
            "AND received_at > now() - interval '1 hour' AND response->>'intent' = 'off_topic'",
            self.who,
        ).fetchone()
        return count

    def event_state(self, event_id: str, lock: bool = False) -> tuple[str, dict | None] | None:
        """(state, stored response), or None if this customer has no such event."""
        query = "SELECT state, response FROM events WHERE tenant = %s AND phone = %s AND event_id = %s"
        return self.conn.execute(
            query + (" FOR UPDATE" if lock else ""), (*self.who, event_id)
        ).fetchone()

    def last_language(self) -> str | None:
        """The language of our last reply to this customer, for a message without words."""
        row = self.conn.execute(
            "SELECT response->>'language' FROM events WHERE tenant = %s AND phone = %s "
            "AND state = 'done' ORDER BY received_at DESC LIMIT 1",
            self.who,
        ).fetchone()
        return row[0] if row else None

    def release_event(self, event_id: str) -> None:
        self.conn.execute(
            "UPDATE events SET lease_until = now() - interval '1 second' "
            "WHERE tenant = %s AND phone = %s AND event_id = %s AND state = 'processing'",
            (*self.who, event_id),
        )

    def finish_event(self, event_id: str, response: dict) -> None:
        self.conn.execute(
            # The clock, not now(): that is when this transaction began.
            "UPDATE events SET state = 'done', response = %s, finished_at = clock_timestamp() "
            "WHERE tenant = %s AND phone = %s AND event_id = %s",
            (Jsonb(response), *self.who, event_id),
        )

    def lock_conversation(self) -> int:
        """Make this customer's other messages wait, and return the highest seq handled."""
        self.conn.execute(
            "INSERT INTO conversations (tenant, phone) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            self.who,
        )
        (last_seq,) = self.conn.execute(
            "SELECT last_seq FROM conversations WHERE tenant = %s AND phone = %s FOR UPDATE",
            self.who,
        ).fetchone()
        return last_seq

    def record_seq(self, seq: int) -> None:
        self.conn.execute(
            "UPDATE conversations SET last_seq = greatest(last_seq, %s) WHERE tenant = %s AND phone = %s",
            (seq, *self.who),
        )

    def _select(self, extra: str, values: tuple) -> list[StoredOrder]:
        # `extra` is only ever a fixed string from this class, never input.
        query = f"SELECT * FROM orders WHERE tenant = %s AND phone = %s {extra} ORDER BY order_id"
        with self.conn.cursor(row_factory=dict_row) as cursor:
            rows = cursor.execute(query, (*self.who, *values)).fetchall()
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
