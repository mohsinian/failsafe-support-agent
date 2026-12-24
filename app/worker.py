"""The threads that pay approved refunds.

A refund is a row in the database, so nothing is lost when the process dies. The
row is still there, marked `sending`, and when its lease has run out a worker
takes it up again. Because every attempt first asks the provider what it has, a
payment that went through just before the crash is found, not repeated.
"""

import logging
import threading

from app import payments, refunds
from app.config import settings

MAX_BACKOFF_SECONDS = 60

log = logging.getLogger(__name__)


def backoff_seconds(attempt: int) -> float:
    """1, 2, 4, 8 ... seconds, at most 60."""
    return min(settings.refund_retry_base_seconds * 2 ** (attempt - 1), MAX_BACKOFF_SECONDS)


def process_one() -> bool:
    """Make one attempt at one refund. False if none was due."""
    refund = refunds.claim_next(settings.refund_lease_seconds)
    if refund is None:
        return False

    order = (refund["tenant"], refund["order_id"], refund["amount_bdt"])
    # No database transaction is open while we wait for the provider.
    outcome = payments.pay(*order, refund["idempotency_key"])

    if outcome.kind == "retry" and refund["attempts"] >= refunds.MAX_ATTEMPTS:
        # Out of attempts. The last one may have worked without our hearing of it.
        found = payments.check(*order)
        if found is None or found.kind == "retry":
            found = payments.Outcome("review", f"gave up after {refund['attempts']} attempts: {outcome.why}")
        outcome = found

    refunds.record(refund, outcome, backoff_seconds(refund["attempts"]))
    log.info(
        "refund %s (%s %s), attempt %s: %s %s",
        refund["id"], refund["tenant"], refund["order_id"], refund["attempts"], outcome.kind, outcome.why,
    )
    return True


def _run(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            busy = process_one()
        except Exception as error:
            # A worker must never die. An interrupted refund comes back when its lease ends.
            log.warning("refund worker failed: %s", type(error).__name__)
            busy = False
        if not busy:
            stop.wait(settings.refund_poll_seconds)


def start() -> threading.Event:
    """Start the workers, and return what stops them."""
    try:
        log.info("unfinished refunds at start: %s", refunds.unfinished() or "none")
    except Exception as error:
        log.warning("could not count unfinished refunds: %s", type(error).__name__)
    stop = threading.Event()
    for number in range(settings.refund_workers):
        threading.Thread(target=_run, args=(stop,), name=f"refunds-{number}", daemon=True).start()
    return stop
