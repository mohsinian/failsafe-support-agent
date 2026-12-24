"""The audit view: who decided what, from which inputs, when. Needs Postgres."""

import psycopg

from app import worker
from app.orders_cleaner import clean_file
from app.setup_db import sync_approvers
from tests.conftest import add_refunds
from tests.test_approvals import KARIM, NADIA, SPEC, client, decide

ORDERS = {(o.tenant, o.order_id): o for o in clean_file().orders}
TEXT = "<script>alert(1)</script> refund ORD-2001"


def send(model, owner_url):
    """An Aurora customer asks for a large refund, through the webhook."""
    with psycopg.connect(owner_url) as conn:
        sync_approvers(conn, SPEC)
    model.script[TEXT] = {"intent": "refund_request", "language": "en", "claim": "damaged"}
    event = {
        "event_id": "a1", "tenant": "aurora", "from": ORDERS["aurora", "ORD-2001"].phone, "seq": 1,
        "sent_at": "2026-12-24T10:00:00+06:00", "text": TEXT,
    }
    assert client.post("/webhook", json=event).status_code == 200


def test_a_refunds_history_names_each_actor_in_order(model, owner_url, provider):
    send(model, owner_url)
    with psycopg.connect(owner_url) as conn:
        (refund,) = conn.execute("SELECT id FROM refunds").fetchone()
    # No photo was sent, which Aurora's policy asks for, so the approver must say so.
    assert decide(refund, "approve").status_code == 409
    approval = {"decision": "approve", "without_photo": True}
    assert client.post(f"/api/refunds/{refund}/decision", json=approval, auth=NADIA).status_code == 200
    worker.process_one()

    trail = client.get(f"/api/refunds/{refund}/audit", auth=NADIA).json()

    steps = [(entry["actor"], entry["outcome"]) for entry in trail["entries"]]
    assert steps == [("agent", "pending_approval"), ("nadia", "approved"),
                     ("worker", "sending"), ("worker", "succeeded")]
    agent = trail["entries"][0]["inputs"]
    assert (agent["understood_by"], agent["intent"], agent["claim"]) == ("scripted", "refund_request", "damaged")
    assert trail["message"]["text"] == TEXT and trail["message"]["response"]["reply"]
    assert trail["refunds"][0]["decided_by"] == "nadia" and trail["refunds"][0]["provider_refund_id"]


def test_a_messages_history_includes_the_model_requests(model, owner_url):
    send(model, owner_url)
    with psycopg.connect(owner_url) as conn:
        conn.execute(
            "INSERT INTO llm_calls (tenant, event_id, provider, model, input_tokens, output_tokens, "
            "cost_usd, latency_ms, result) VALUES ('aurora', 'a1', 'zai', 'glm', 800, 60, 0.00015, 1500, 'ok')"
        )

    trail = client.get("/api/audit?tenant=aurora&event_id=a1", auth=NADIA).json()

    assert [(call["model"], call["result"]) for call in trail["model_calls"]] == [("glm", "ok")]
    assert trail["message"]["event_id"] == "a1" and len(trail["entries"]) == 1


def test_only_the_brands_own_approvers_can_read_it(model, owner_url):
    send(model, owner_url)
    with psycopg.connect(owner_url) as conn:
        (refund,) = conn.execute("SELECT id FROM refunds").fetchone()
    paths = ["/api/audit?tenant=aurora&event_id=a1", f"/api/refunds/{refund}/audit"]
    for path in paths:
        assert client.get(path).status_code == 401
        assert client.get(path, auth=KARIM).status_code == 404  # ByteKart only
    page = client.get(f"/audit?refund_id={refund}", auth=KARIM).text
    assert "Nothing found" in page and "ORD-2001" not in page


def test_the_page_shows_what_the_customer_wrote_as_text(model, owner_url):
    send(model, owner_url)
    page = client.get("/audit?tenant=aurora&event_id=a1", auth=NADIA)
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert "&lt;script&gt;" in page.text and "<script>alert" not in page.text
    assert "pending approval" in page.text  # what was decided, in words


def test_a_refund_with_no_message_still_has_a_history(clean, provider):
    with psycopg.connect(clean) as conn:
        sync_approvers(conn, SPEC)
    first, second = add_refunds(clean, 2, "approved")
    worker.process_one()
    worker.process_one()

    trail = client.get(f"/api/refunds/{first}/audit", auth=NADIA).json()

    assert trail["message"] is None
    assert {entry["refund_id"] for entry in trail["entries"]} == {first}  # not the other one's
    assert client.get("/audit?refund_id=999999", auth=NADIA).status_code == 200
    assert client.get("/audit?refund_id=abc", auth=NADIA).status_code == 200
