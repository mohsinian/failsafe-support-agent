"""200 refunds through the client's real mock, which fails at random. Needs Postgres.

The mock is unchanged: 10% of calls answer 429, 15% answer 500, and 20% move the
money and answer 12 seconds late. With a 1 second timeout here, each of those
late answers is a payment we never hear about.
"""

import time

import httpx2
import psycopg

from app import worker
from app.config import settings
from tests.conftest import add_refunds
from tests.providers import running_mock

REFUNDS = 200


def test_no_order_is_paid_twice_and_none_is_left_unfinished(clean, monkeypatch):
    with running_mock() as url:
        monkeypatch.setattr(settings, "payments_url", url)
        monkeypatch.setattr(settings, "payment_timeout_seconds", 1)
        monkeypatch.setattr(settings, "refund_retry_base_seconds", 0.05)
        monkeypatch.setattr(settings, "refund_poll_seconds", 0.1)
        monkeypatch.setattr(settings, "refund_workers", 8)
        add_refunds(clean, REFUNDS)

        stop = worker.start()
        try:
            unfinished = _wait_until_finished(clean, seconds=240)
        finally:
            stop.set()

        records = httpx2.get(f"{url}/refunds", timeout=10).json()["refunds"]
        with psycopg.connect(clean) as conn:
            ours = conn.execute("SELECT tenant, order_id, amount_bdt, state, provider_refund_id FROM refunds").fetchall()
            problems = conn.execute(
                "SELECT inputs->>'why', count(*) FROM audit_log WHERE outcome = 'will_retry' GROUP BY 1 ORDER BY 1"
            ).fetchall()

    # Shown with `pytest -s`: what the mock put the workers through.
    states = [row[3] for row in ours]
    print(f"\n{states.count('succeeded')} succeeded, {states.count('needs_review')} need a person, "
          f"{len(records)} payments at the provider. Retries: {dict(problems)}")

    assert unfinished == 0
    assert len(ours) == REFUNDS

    paid = {(r["tenant"], r["order_id"]): (r["amount_bdt"], r["refund_id"]) for r in records}
    assert len(paid) == len(records), "an order was paid twice"

    for tenant, order_id, amount, state, provider_id in ours:
        assert state in ("succeeded", "needs_review")
        if state == "succeeded":
            assert paid[tenant, order_id] == (amount, provider_id)


def _wait_until_finished(owner_url: str, seconds: float) -> int:
    deadline = time.monotonic() + seconds
    with psycopg.connect(owner_url, autocommit=True) as conn:
        while True:
            (left,) = conn.execute(
                "SELECT count(*) FROM refunds WHERE state IN ('approved', 'sending')"
            ).fetchone()
            if not left or time.monotonic() > deadline:
                return left
            time.sleep(0.5)
