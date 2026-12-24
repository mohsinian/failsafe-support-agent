"""Everything that happens to a refund after it has been created.

Runs as the `agent_ops` role. Each change is a conditional UPDATE ("only if it
is still in the state I expect"), so two workers or two approvers cannot both
make it, and is written to the audit log in the same transaction.
"""

from psycopg import Connection
from psycopg.types.json import Jsonb

from app.db import ops_session
from app.payments import Outcome

MAX_ATTEMPTS = 8

# A person's decision: (the state it applies to, the state it leads to).
DECISIONS = {
    "approve": ("pending_approval", "approved"),
    "reject": ("pending_approval", "rejected"),
    "retry": ("needs_review", "approved"),  # one more attempt, checked like any other
}


def audit(conn: Connection, refund: dict, actor: str, outcome: str, inputs: dict) -> None:
    conn.execute(
        "INSERT INTO audit_log (tenant, event_id, refund_id, actor, action, inputs, outcome, "
        "policy_version) VALUES (%s, %s, %s, %s, 'refund', %s, %s, %s)",
        (refund["tenant"], refund["event_id"], refund["id"], actor, Jsonb(inputs), outcome,
         refund["policy_version"]),
    )


# Workers


def claim_next(lease_seconds: float) -> dict | None:
    """Take one refund that is due, and mark it `sending`.

    This is committed before the provider is called. If the process dies during
    the call, the row stays `sending`, and after the lease another worker takes
    it up. SKIP LOCKED lets several workers claim without waiting for each other.
    """
    with ops_session() as conn:
        refund = conn.execute(
            """
            UPDATE refunds SET state = 'sending', attempts = attempts + 1,
                   lease_until = now() + make_interval(secs => %s), next_attempt_at = NULL
            WHERE id = (
                SELECT id FROM refunds
                WHERE state IN ('approved', 'sending')
                  AND (lease_until IS NULL OR lease_until < now())
                  AND (next_attempt_at IS NULL OR next_attempt_at <= now())
                ORDER BY id
                FOR UPDATE SKIP LOCKED
                LIMIT 1)
            RETURNING *
            """,
            (lease_seconds,),
        ).fetchone()
        if refund:
            audit(conn, refund, "worker", "sending", {"attempt": refund["attempts"]})
    return refund


def record(refund: dict, outcome: Outcome, retry_in_seconds: float) -> None:
    """Store what an attempt led to."""
    if outcome.kind == "paid":
        state, note, wait = "succeeded", None, None
    elif outcome.kind == "review":
        state, note, wait = "needs_review", outcome.why, None
    else:
        state, note, wait = "sending", outcome.why, retry_in_seconds

    with ops_session() as conn:
        # `attempts` must still be ours. A worker that was too slow, so that its
        # lease ran out and another took over, records nothing.
        stored = conn.execute(
            """
            UPDATE refunds SET state = %s, note = %s, lease_until = NULL,
                   next_attempt_at = now() + make_interval(secs => %s),
                   provider_refund_id = coalesce(%s, provider_refund_id)
            WHERE id = %s AND state = 'sending' AND attempts = %s
            RETURNING *
            """,
            (state, note, wait, outcome.refund_id, refund["id"], refund["attempts"]),
        ).fetchone()
        if stored:
            inputs = {"attempt": refund["attempts"], "why": outcome.why, "provider_refund_id": outcome.refund_id}
            audit(conn, stored, "worker", "will_retry" if state == "sending" else state, inputs)


def unfinished() -> dict[str, int]:
    """How many refunds are not finished, by state. Reported when the app starts."""
    with ops_session() as conn:
        rows = conn.execute(
            "SELECT state, count(*) AS n FROM refunds "
            "WHERE state IN ('approved', 'sending', 'needs_review') GROUP BY state"
        ).fetchall()
    return {row["state"]: row["n"] for row in rows}


# People


def decide(refund_id: int, decision: str, who: str, brands: list[str]) -> tuple[str, dict | None]:
    """("done", refund), ("conflict", refund as it is) or ("not_found", None).

    The UPDATE only matches while the refund is still waiting. Of two approvers
    who click together, the database lets one change the row; the other's
    UPDATE then matches nothing and they are told who was first.
    """
    before, after = DECISIONS[decision]
    with ops_session() as conn:
        refund = conn.execute(
            """
            UPDATE refunds SET state = %s, decided_by = %s, decided_at = now(),
                   next_attempt_at = NULL, lease_until = NULL
            WHERE id = %s AND tenant = ANY(%s) AND state = %s
            RETURNING *
            """,
            (after, who, refund_id, brands, before),
        ).fetchone()
        if refund:
            audit(conn, refund, who, after, {"decision": decision, "amount_bdt": refund["amount_bdt"]})
            return "done", refund
        # Another brand's refund reads like one that does not exist.
        refund = conn.execute(
            "SELECT * FROM refunds WHERE id = %s AND tenant = ANY(%s)", (refund_id, brands)
        ).fetchone()
    return ("conflict", refund) if refund else ("not_found", None)


def list_refunds(brands: list[str], states: list[str], limit: int = 200) -> list[dict]:
    """Newest first, with the facts about the order that an approver needs."""
    with ops_session() as conn:
        return conn.execute(
            """
            SELECT r.id, r.tenant, r.order_id, r.amount_bdt, r.state, r.reason, r.note,
                   r.attempts, r.decided_by, r.decided_at, r.provider_refund_id,
                   r.policy_version, r.created_at,
                   o.item, o.status AS order_status, o.payment, o.phone
            FROM refunds r JOIN orders o USING (tenant, order_id)
            WHERE r.tenant = ANY(%s) AND r.state = ANY(%s)
            ORDER BY r.id DESC
            LIMIT %s
            """,
            (brands, states, limit),
        ).fetchall()
