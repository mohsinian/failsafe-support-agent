"""Approving and rejecting refunds, by API and by page. Needs Postgres."""

import re
import threading
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import worker
from app.approvers import parse_approvers, token_hash
from app.main import app
from app.setup_db import sync_approvers
from tests.conftest import add_refunds

client = TestClient(app)

NADIA = ("nadia", "nadia-test-token-0001")  # all brands, admin
KARIM = ("karim", "karim-test-token-0002")  # ByteKart only
SPEC = f"{NADIA[0]}:{NADIA[1]}:aurora,bytekart,greenleaf:admin; {KARIM[0]}:{KARIM[1]}:bytekart"


@pytest.fixture
def approvers(clean):
    with psycopg.connect(clean) as conn:
        sync_approvers(conn, SPEC)
    return clean


def decide(refund_id, decision, who=NADIA):
    return client.post(f"/api/refunds/{refund_id}/decision", json={"decision": decision}, auth=who)


def states(owner_url):
    with psycopg.connect(owner_url) as conn:
        return [s for (s,) in conn.execute("SELECT state FROM refunds ORDER BY id")]


def decisions_audited(owner_url):
    with psycopg.connect(owner_url) as conn:
        return conn.execute(
            "SELECT actor, outcome FROM audit_log WHERE actor NOT IN ('agent', 'worker') ORDER BY id"
        ).fetchall()


def test_signing_in_is_required(approvers):
    for auth in (None, ("nadia", "wrong-token-but-long-enough"), ("nobody", NADIA[1])):
        assert client.get("/api/refunds", auth=auth).status_code == 401
        assert client.get("/approvals", auth=auth).status_code == 401


def test_only_a_hash_of_the_token_is_stored(approvers):
    with psycopg.connect(approvers) as conn:
        stored = [h for (h,) in conn.execute("SELECT token_hash FROM approvers ORDER BY name")]
    assert stored == [token_hash(KARIM[1]), token_hash(NADIA[1])]


def test_an_approver_sees_and_decides_only_their_own_brands(approvers):
    [aurora] = add_refunds(approvers, 1, "pending_approval", tenant="aurora")
    [bytekart] = add_refunds(approvers, 1, "pending_approval", tenant="bytekart")

    seen = client.get("/api/refunds", auth=KARIM).json()["refunds"]
    assert [refund["id"] for refund in seen] == [bytekart]
    assert decide(aurora, "approve", KARIM).status_code == 404
    assert states(approvers) == ["pending_approval", "pending_approval"]


def test_approving_is_recorded_with_who_and_leads_to_one_payment(approvers, provider):
    [refund] = add_refunds(approvers, 1, "pending_approval")
    assert decide(refund, "approve").json() == {"id": refund, "state": "approved", "decided_by": "nadia"}
    worker.process_one()
    assert states(approvers) == ["succeeded"] and len(provider.records) == 1
    assert decisions_audited(approvers) == [("nadia", "approved")]


def test_a_rejected_refund_is_never_paid(approvers, provider):
    [refund] = add_refunds(approvers, 1, "pending_approval")
    assert decide(refund, "reject").status_code == 200
    again = decide(refund, "approve", KARIM)
    assert again.status_code == 409 and "rejected by nadia" in again.json()["detail"]
    assert worker.process_one() is False and provider.posts == 0


def test_b05_two_approvers_at_once_give_one_decision_every_time(approvers):
    """100 races: each refund gets an approve and a reject at the same moment."""
    ids = add_refunds(approvers, 100, "pending_approval")

    def click(job):
        refund, decision, who, together = job
        together.wait()
        return refund, decide(refund, decision, who).status_code

    jobs = []
    for refund in ids:
        together = threading.Barrier(2)
        jobs += [(refund, "approve", NADIA, together), (refund, "reject", KARIM, together)]
    with ThreadPoolExecutor(8) as threads:
        answers = list(threads.map(click, jobs))

    for refund in ids:
        assert sorted(code for number, code in answers if number == refund) == [200, 409]
    assert len(decisions_audited(approvers)) == 100


def test_b05_two_approvals_at_once_pay_once(approvers, provider):
    [refund] = add_refunds(approvers, 1, "pending_approval")
    with ThreadPoolExecutor(2) as threads:
        codes = list(threads.map(lambda who: decide(refund, "approve", who).status_code, [NADIA, KARIM]))
    while worker.process_one():
        pass
    assert sorted(codes) == [200, 409] and provider.posts == 1


def test_a_stuck_refund_can_be_tried_again(approvers, provider):
    [refund] = add_refunds(approvers, 1, "needs_review")
    assert decide(refund, "approve").status_code == 409  # not a new approval
    assert decide(refund, "retry").status_code == 200
    worker.process_one()
    assert states(approvers) == ["succeeded"]


def test_the_api_takes_json_only(approvers):
    """Another website can make a browser post plain text with the approver's sign-in."""
    [refund] = add_refunds(approvers, 1, "pending_approval")
    reply = client.post(
        f"/api/refunds/{refund}/decision",
        content='{"decision": "approve"}',
        headers={"Content-Type": "text/plain"},
        auth=NADIA,
    )
    assert reply.status_code == 422 and states(approvers) == ["pending_approval"]


def csrf_token(who):
    page = client.get("/approvals", auth=who).text
    return re.search(r'name="csrf" value="([0-9a-f]+)"', page).group(1)


def submit(refund_id, fields, who=NADIA):
    return client.post(f"/approvals/{refund_id}", data=fields, auth=who, follow_redirects=False)


def test_the_page_needs_its_own_token_to_change_anything(approvers):
    [refund] = add_refunds(approvers, 1, "pending_approval")
    assert submit(refund, {"decision": "approve"}).status_code == 422
    assert submit(refund, {"decision": "approve", "csrf": "0" * 64}).status_code == 403
    assert submit(refund, {"decision": "approve", "csrf": csrf_token(KARIM)}).status_code == 403
    assert states(approvers) == ["pending_approval"]


def test_approving_from_the_page(approvers):
    [refund] = add_refunds(approvers, 1, "pending_approval")
    fields = {"decision": "approve", "csrf": csrf_token(NADIA)}
    first, second = submit(refund, fields), submit(refund, fields)
    assert (first.status_code, first.headers["location"]) == (303, "/approvals?message=saved")
    assert second.headers["location"] == "/approvals?message=already"
    assert states(approvers) == ["approved"]


def test_the_page_shows_order_text_as_text(approvers):
    add_refunds(approvers, 1, "pending_approval")
    with psycopg.connect(approvers) as conn:
        conn.execute("UPDATE orders SET item = '<script>alert(1)</script>' WHERE item = 'test item'")
    reply = client.get("/approvals", auth=NADIA)
    assert "<script>alert(1)</script>" not in reply.text and "&lt;script&gt;" in reply.text
    assert reply.headers["x-frame-options"] == "DENY"


@pytest.mark.parametrize(
    "spec",
    [
        "nadia:short:aurora",
        "nadia:a-long-enough-token-here:nobrand",
        "nadia:a-long-enough-token-here",
        "nadia:a-long-enough-token-here:aurora:owner",
    ],
)
def test_a_wrong_approver_setting_is_refused_without_printing_it(spec):
    with pytest.raises(ValueError) as error:
        parse_approvers(spec)
    assert "a-long-enough-token-here" not in str(error.value) and "short" not in str(error.value)


def test_an_empty_approver_setting_keeps_the_list(approvers):
    with psycopg.connect(approvers) as conn:
        sync_approvers(conn, "")
        assert conn.execute("SELECT count(*) FROM approvers").fetchone() == (2,)
