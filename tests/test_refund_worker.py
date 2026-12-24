"""Paying refunds: exactly once, whatever the provider does. Needs Postgres."""

from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg import errors

from app import refunds, worker
from app.config import settings
from app.db import OPS_ROLE, role_url
from app.payments import Outcome
from tests.conftest import add_refunds


def row(owner_url, refund_id):
    with psycopg.connect(owner_url, row_factory=psycopg.rows.dict_row) as conn:
        return conn.execute("SELECT * FROM refunds WHERE id = %s", (refund_id,)).fetchone()


def history(owner_url, refund_id):
    with psycopg.connect(owner_url) as conn:
        rows = conn.execute("SELECT outcome FROM audit_log WHERE refund_id = %s ORDER BY id", (refund_id,))
        return [outcome for (outcome,) in rows]


def drain():
    """Run the worker until nothing is due."""
    for _ in range(100):
        if not worker.process_one():
            return
    raise AssertionError("the worker never ran out of work")


def test_an_approved_refund_is_paid_once_and_audited(clean, provider):
    [refund] = add_refunds(clean, 1)
    drain()
    paid = row(clean, refund)
    assert paid["state"] == "succeeded" and paid["attempts"] == 1
    assert [r["refund_id"] for r in provider.records] == [paid["provider_refund_id"]]
    assert history(clean, refund) == ["sending", "succeeded"]


def test_a_provider_address_ending_in_a_slash_still_works(clean, provider, monkeypatch):
    monkeypatch.setattr(settings, "payments_url", provider.url + "/")
    [refund] = add_refunds(clean, 1)
    drain()
    assert row(clean, refund)["state"] == "succeeded"


@pytest.mark.parametrize("state", ["pending_approval", "rejected", "needs_review", "succeeded"])
def test_only_approved_refunds_are_paid(clean, provider, state):
    add_refunds(clean, 1, state)
    drain()
    assert provider.posts == 0


def test_b06_a_payment_that_times_out_is_found_not_repeated(clean, provider):
    provider.script = ["late"]  # the money moves, the answer comes too late
    [refund] = add_refunds(clean, 1)
    drain()
    assert row(clean, refund)["state"] == "succeeded"
    assert provider.posts == 1 and len(provider.records) == 1
    assert history(clean, refund) == ["sending", "will_retry", "sending", "succeeded"]


def test_b07_failures_are_retried_until_one_works(clean, provider):
    provider.script = ["500", "429", "500"]
    [refund] = add_refunds(clean, 1)
    drain()
    assert row(clean, refund)["state"] == "succeeded" and row(clean, refund)["attempts"] == 4
    assert len(provider.records) == 1


def test_b07_after_eight_failures_a_person_is_asked(clean, provider):
    provider.script = ["500"] * 20
    [refund] = add_refunds(clean, 1)
    drain()
    stuck = row(clean, refund)
    assert stuck["state"] == "needs_review" and stuck["attempts"] == refunds.MAX_ATTEMPTS
    assert "answered 500" in stuck["note"]
    assert provider.posts == refunds.MAX_ATTEMPTS and provider.records == []


def test_a_late_answer_on_the_last_attempt_is_still_found(clean, provider):
    provider.script = ["500"] * (refunds.MAX_ATTEMPTS - 1) + ["late"]
    [refund] = add_refunds(clean, 1)
    drain()
    assert row(clean, refund)["state"] == "succeeded" and len(provider.records) == 1


def test_the_wait_between_attempts_doubles_up_to_a_minute(monkeypatch):
    monkeypatch.setattr(settings, "refund_retry_base_seconds", 1)
    assert [worker.backoff_seconds(n) for n in range(1, 9)] == [1, 2, 4, 8, 16, 32, 60, 60]


def test_a_refund_waiting_to_retry_is_left_alone(clean, provider, monkeypatch):
    monkeypatch.setattr(settings, "refund_retry_base_seconds", 60)
    provider.script = ["500"]
    add_refunds(clean, 1)
    assert worker.process_one() is True
    assert worker.process_one() is False


def test_a_key_conflict_is_not_retried(clean, provider):
    provider.script = ["409"]
    [refund] = add_refunds(clean, 1)
    drain()
    assert row(clean, refund)["state"] == "needs_review" and provider.posts == 1


def test_nothing_is_sent_if_the_provider_already_has_a_different_refund(clean, provider):
    [refund] = add_refunds(clean, 1)
    order = row(clean, refund)
    provider.add(order["tenant"], order["order_id"], 99999)  # made by someone else
    drain()
    assert row(clean, refund)["state"] == "needs_review" and provider.posts == 0


def test_nothing_is_sent_while_the_provider_cannot_be_asked(clean, provider, monkeypatch):
    monkeypatch.setattr(settings, "payments_url", "http://127.0.0.1:9")  # nothing listens
    [refund] = add_refunds(clean, 1)
    drain()
    assert row(clean, refund)["state"] == "needs_review" and provider.posts == 0


def test_b08_a_refund_left_mid_payment_is_completed_without_paying_again(clean, provider):
    """What a killed process leaves behind: `sending`, an expired lease, money already moved."""
    [refund] = add_refunds(clean, 1)
    claimed = refunds.claim_next(lease_seconds=0)
    provider.add(claimed["tenant"], claimed["order_id"], claimed["amount_bdt"])

    drain()

    assert row(clean, refund)["state"] == "succeeded"
    assert provider.posts == 0 and len(provider.records) == 1


def test_a_refund_being_paid_is_not_taken_by_a_second_worker(clean, provider):
    add_refunds(clean, 1)
    assert refunds.claim_next(lease_seconds=60) is not None
    assert refunds.claim_next(lease_seconds=60) is None


def test_workers_claiming_together_never_get_the_same_refund(clean):
    wanted = set(add_refunds(clean, 40))
    with ThreadPoolExecutor(8) as threads:
        claimed = list(threads.map(lambda _: refunds.claim_next(60), range(60)))
    ids = [refund["id"] for refund in claimed if refund]
    assert len(ids) == len(set(ids)) == 40 and set(ids) == wanted


def test_a_worker_that_was_too_slow_records_nothing(clean):
    [refund] = add_refunds(clean, 1)
    slow = refunds.claim_next(lease_seconds=0)
    refunds.claim_next(lease_seconds=60)  # the lease ran out, another worker has it now
    refunds.record(slow, Outcome("review", "too late"), 0)
    assert row(clean, refund)["state"] == "sending"


@pytest.mark.parametrize("state", ["succeeded", "rejected"])
def test_the_database_refuses_to_move_a_finished_refund(clean, state):
    [refund] = add_refunds(clean, 1, state)
    with psycopg.connect(role_url(clean, OPS_ROLE)) as conn:
        with pytest.raises(errors.RaiseException):
            conn.execute("UPDATE refunds SET state = 'approved' WHERE id = %s", (refund,))


def test_the_database_refuses_to_skip_approval(clean):
    [refund] = add_refunds(clean, 1, "pending_approval")
    with psycopg.connect(role_url(clean, OPS_ROLE)) as conn:
        with pytest.raises(errors.RaiseException):
            conn.execute("UPDATE refunds SET state = 'sending' WHERE id = %s", (refund,))


def test_no_app_role_can_change_a_refunds_amount(clean):
    add_refunds(clean, 1)
    with psycopg.connect(role_url(clean, OPS_ROLE)) as conn:
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute("UPDATE refunds SET amount_bdt = 1")
