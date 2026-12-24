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


def decide(
    refund_id: int, decision: str, who: str, brands: list[str], without_photo: bool = False
) -> tuple[str, dict | None]:
    """("done", refund), ("no_photo", refund), ("conflict", refund as it is) or ("not_found", None).

    The UPDATE only matches while the refund is still waiting. Of two approvers
    who click together, the database lets one change the row; the other's
    UPDATE then matches nothing and they are told who was first.

    A refund that needs a photo is only approved once one has arrived, unless the
    approver says to approve without it. That is checked in the same UPDATE.
    """
    before, after = DECISIONS[decision]
    photo_not_required = decision != "approve" or without_photo
    with ops_session() as conn:
        refund = conn.execute(
            """
            UPDATE refunds SET state = %s, decided_by = %s, decided_at = now(),
                   next_attempt_at = NULL, lease_until = NULL
            WHERE id = %s AND tenant = ANY(%s) AND state = %s
              AND (%s OR NOT needs_photo OR EXISTS (
                  SELECT 1 FROM photos p
                  WHERE p.tenant = refunds.tenant AND p.order_id = refunds.order_id))
            RETURNING *
            """,
            (after, who, refund_id, brands, before, photo_not_required),
        ).fetchone()
        if refund:
            inputs = {"decision": decision, "amount_bdt": refund["amount_bdt"]}
            if decision == "approve":
                # What the approver had in front of them.
                inputs["photos"] = conn.execute(
                    "SELECT count(*) AS n FROM photos WHERE tenant = %s AND order_id = %s",
                    (refund["tenant"], refund["order_id"]),
                ).fetchone()["n"]
            audit(conn, refund, who, after, inputs)
            return "done", refund
        # Another brand's refund reads like one that does not exist.
        refund = conn.execute(
            "SELECT * FROM refunds WHERE id = %s AND tenant = ANY(%s)", (refund_id, brands)
        ).fetchone()
    if not refund:
        return "not_found", None
    # Still waiting, so only the missing photo can have stopped it.
    return ("no_photo" if refund["state"] == before else "conflict"), refund


def list_refunds(brands: list[str], states: list[str], limit: int = 200) -> list[dict]:
    """Newest first, with the facts about the order that an approver needs."""
    with ops_session() as conn:
        refunds = conn.execute(
            """
            SELECT r.id, r.tenant, r.order_id, r.amount_bdt, r.state, r.reason, r.note,
                   r.attempts, r.decided_by, r.decided_at, r.provider_refund_id,
                   r.policy_version, r.created_at, r.needs_photo,
                   o.item, o.status AS order_status, o.payment, o.phone
            FROM refunds r JOIN orders o USING (tenant, order_id)
            WHERE r.tenant = ANY(%s) AND r.state = ANY(%s)
            ORDER BY r.id DESC
            LIMIT %s
            """,
            (brands, states, limit),
        ).fetchall()
        photos = conn.execute(
            # seen_before: the very same file was also sent for another order of this brand.
            """
            SELECT p.id, p.tenant, p.order_id, p.verdict, p.checked_by, p.created_at,
                   EXISTS (SELECT 1 FROM photos q WHERE q.tenant = p.tenant
                           AND q.sha256 = p.sha256 AND q.order_id <> p.order_id) AS seen_before
            FROM photos p WHERE p.tenant = ANY(%s) AND p.order_id = ANY(%s)
            ORDER BY p.id DESC
            """,
            (brands, [refund["order_id"] for refund in refunds]),
        ).fetchall()
    for refund in refunds:
        order = (refund["tenant"], refund["order_id"])
        refund["photos"] = [photo for photo in photos if (photo["tenant"], photo["order_id"]) == order]
    return refunds


def picture(photo_id: int, brands: list[str]) -> bytes | None:
    """The JPEG. None both for another brand's photo and for one that does not exist."""
    with ops_session() as conn:
        row = conn.execute(
            "SELECT picture FROM photos WHERE id = %s AND tenant = ANY(%s)", (photo_id, brands)
        ).fetchone()
    return row["picture"] if row else None
