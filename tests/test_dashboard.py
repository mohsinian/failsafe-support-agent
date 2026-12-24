"""The dashboard: numbers per brand, alerts, and who may see them."""

from decimal import Decimal

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import dashboard
from app.approvers import BRANDS
from app.config import settings
from app.main import app
from app.orders_cleaner import clean_file
from app.setup_db import sync_approvers
from tests.conftest import add_refunds
from tests.test_approvals import KARIM, NADIA, SPEC

ORDERS = {(o.tenant, o.order_id): o for o in clean_file().orders}
client = TestClient(app)


# The alert rules. No database.


def numbers(**changed) -> dict:
    """One brand's numbers, with nothing wrong except what is given."""
    return {**dashboard.EMPTY, "cost_per_message": None, **changed}


def rules(hour=None, day=None, budget=0.0, payments_ok=True):
    quiet = {brand: numbers() for brand in BRANDS}
    return dashboard.alert_rules({**quiet, **(hour or {})}, {**quiet, **(day or {})}, budget, payments_ok)


def test_nothing_wrong_means_no_alert():
    assert rules(hour={"aurora": numbers(messages=50, requests=50, failed=2, waiting=3, oldest_hours=1.0)}) == []


@pytest.mark.parametrize(
    "changed, level, words",
    [
        ({"needs_person": 2}, "critical", "need a person: 2"),
        ({"retrying": 1}, "warning", "3 times or more: 1"),
        ({"without_model": 4}, "warning", "without a model in the last hour: 4"),
        ({"waiting": 2, "oldest_hours": 5.2}, "warning", "waited 5 hours for approval (2 waiting)"),
        ({"stuck": 1}, "warning", "unfinished: 1"),
    ],
)
def test_a_brands_problem_is_named(changed, level, words):
    [alert] = rules(hour={"bytekart": numbers(**changed)})
    assert (alert.level, alert.brand) == (level, "bytekart") and words in alert.text


@pytest.mark.parametrize(
    "requests, failed, level",
    [(3, 3, None), (10, 1, None), (10, 2, "warning"), (10, 5, "critical"), (4, 4, "critical")],
)
def test_models_failing_is_judged_by_share_once_there_are_enough(requests, failed, level):
    found = rules(hour={"aurora": numbers(requests=requests, failed=failed)})
    assert [alert.level for alert in found] == ([level] if level else [])


def test_budget_provider_and_cost_are_watched_and_the_worst_comes_first():
    found = rules(
        day={"aurora": numbers(cost_per_message=Decimal("0.006"))}, budget=1.2, payments_ok=False
    )
    assert [alert.level for alert in found] == ["critical", "warning", "warning"]
    assert "budget is used up" in found[0].text and "payment provider" in found[1].text
    assert found[2].brand == "aurora" and "0.0060" in found[2].text
    [near] = rules(budget=0.85)
    assert near.level == "warning" and "85%" in near.text


# Through the database. Needs Postgres.


@pytest.fixture
def approvers(model, owner_url):
    with psycopg.connect(owner_url) as conn:
        sync_approvers(conn, SPEC)
    return owner_url


def send(model, order_id, tenant, text, understood, event_id):
    model.script[text] = understood
    event = {
        "event_id": event_id, "tenant": tenant, "from": ORDERS[tenant, order_id].phone, "seq": 1,
        "sent_at": "2026-12-25T10:00:00+06:00", "text": text,
    }
    assert client.post("/webhook", json=event).status_code == 200


def add_model_call(owner_url, tenant, result="ok", cost="0.0002", event_id="x", hours_ago=0):
    with psycopg.connect(owner_url) as conn:
        conn.execute(
            "INSERT INTO llm_calls (at, tenant, event_id, provider, model, input_tokens, output_tokens, "
            "cost_usd, latency_ms, result) VALUES (now() - make_interval(hours => %s), %s, %s, 'zai', "
            "'glm', 800, 60, %s, 900, %s)", (hours_ago, tenant, event_id, cost, result)
        )


def view(who=NADIA, days=1):
    reply = client.get(f"/api/dashboard?days={days}", auth=who)
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_each_brand_gets_its_own_numbers(approvers, model, provider):
    send(model, "ORD-2001", "aurora", "ORD-2001 torn, refund",
         {"intent": "refund_request", "language": "en", "claim": "damaged"}, "d1")
    send(model, "ORD-1005", "bytekart", "where is ORD-1005?", {"intent": "order_lookup", "language": "en"}, "d2")
    send(model, "ORD-1005", "bytekart", "I want a person", {"intent": "handover", "language": "en"}, "d3")
    add_model_call(approvers, "bytekart", cost="0.0003")
    add_model_call(approvers, "bytekart", "timeout", cost="0")
    add_model_call(approvers, "bytekart", "no clear speech", cost="0.0001")
    add_model_call(approvers, "bytekart", "http 500", hours_ago=48)  # before the last 24 hours

    brands = view()["numbers"]

    aurora, bytekart, greenleaf = brands["aurora"], brands["bytekart"], brands["greenleaf"]
    assert (aurora["messages"], aurora["waiting"], aurora["waiting_bdt"], aurora["without_photo"]) == (1, 1, 6800, 1)
    assert (bytekart["messages"], bytekart["handed_over"], bytekart["waiting"]) == (2, 1, 0)
    assert (bytekart["requests"], bytekart["failed"]) == (3, 1)  # silence is not a failure
    assert bytekart["cost_usd"] == pytest.approx(0.0004) and bytekart["cost_per_message"] == pytest.approx(0.0002)
    assert 0 < bytekart["median_seconds"] <= bytekart["slow_seconds"] < 60
    assert greenleaf["messages"] == 0 and greenleaf["cost_per_message"] is None
    assert view(days=7)["numbers"]["bytekart"]["requests"] == 4


def test_failures_and_reasons_are_listed(approvers, model, provider):
    send(model, "ORD-1005", "bytekart", "I want a person", {"intent": "handover", "language": "en"}, "d1")
    add_model_call(approvers, "bytekart", "timeout")
    add_model_call(approvers, "bytekart", "timeout")

    problems = view()["problems"]

    assert problems["models"] == [{"tenant": "bytekart", "model": "glm", "result": "timeout", "n": 2}]
    assert problems["handovers"] == [{"tenant": "bytekart", "reason": "the customer asked for a person", "n": 1}]


def test_a_message_read_without_a_model_is_counted_and_alerted(approvers, model, provider):
    send(model, "ORD-1005", "bytekart", "cancel ORD-1005", RuntimeError("down"), "d1")

    seen = view()

    assert seen["numbers"]["bytekart"]["without_model"] == 1
    assert any("without a model" in alert["text"] for alert in seen["alerts"])


def test_long_waits_and_unfinished_messages_are_alerted(approvers, model, provider):
    add_refunds(approvers, 2, "pending_approval", tenant="greenleaf")
    with psycopg.connect(approvers) as conn:
        conn.execute("UPDATE refunds SET created_at = now() - interval '6 hours'")
        conn.execute(
            "INSERT INTO events (tenant, event_id, phone, seq, sent_at, text, lease_until) VALUES "
            "('greenleaf', 'stuck', '+8801700000000', 1, now(), 'x', now() - interval '10 minutes')"
        )

    seen = view()

    assert seen["numbers"]["greenleaf"]["stuck"] == 1
    assert seen["numbers"]["greenleaf"]["oldest_hours"] == pytest.approx(6, abs=0.1)
    texts = " ".join(alert["text"] for alert in seen["alerts"] if alert["brand"] == "greenleaf")
    assert "waited 6 hours" in texts and "unfinished: 1" in texts


def test_a_pinger_hears_of_anything_critical_and_learns_nothing_else(approvers, model, provider):
    assert client.get("/alerts").status_code == 200
    add_refunds(approvers, 1, "needs_review", tenant="aurora")

    reply = client.get("/alerts")

    assert reply.status_code == 503 and reply.json() == {"critical": 1, "warning": 0}


def test_a_provider_that_does_not_answer_is_a_warning(approvers, model, monkeypatch):
    monkeypatch.setattr(settings, "payments_url", "http://127.0.0.1:9")
    reply = client.get("/alerts")
    assert reply.status_code == 200 and reply.json() == {"critical": 0, "warning": 1}


def test_an_approver_sees_only_their_own_brands(approvers, model, provider):
    send(model, "ORD-2001", "aurora", "person please", {"intent": "handover", "language": "en"}, "d1")
    add_refunds(approvers, 1, "needs_review", tenant="aurora")
    add_model_call(approvers, "aurora", "timeout")

    assert client.get("/dashboard").status_code == 401
    assert client.get("/api/dashboard").status_code == 401
    seen = view(KARIM)  # ByteKart only
    assert list(seen["numbers"]) == ["bytekart"] and seen["problems"] == {"models": [], "handovers": []}
    assert seen["alerts"] == []
    page = client.get("/dashboard", auth=KARIM).text
    assert "aurora" not in page and "greenleaf" not in page


def test_the_page_shows_numbers_and_alerts(approvers, model, provider):
    empty = client.get("/dashboard", auth=NADIA)
    assert empty.status_code == 200 and "No alerts." in empty.text and "None failed." in empty.text
    assert empty.headers["cache-control"] == "no-store"
    send(model, "ORD-2001", "aurora", "ORD-2001 torn, refund",
         {"intent": "refund_request", "language": "en", "claim": "damaged"}, "d1")
    add_refunds(approvers, 1, "needs_review", tenant="bytekart")
    add_model_call(approvers, "aurora", "<script>alert(1)</script>")

    page = client.get("/dashboard?days=7", auth=NADIA).text

    assert "Critical" in page and "need a person: 1" in page and "BDT 6,800" in page and "Last 7 days" in page
    assert "None failed." not in page and "Nobody was needed." in page
    assert "&lt;script&gt;" in page and "<script>alert(1)" not in page
    assert client.get("/dashboard?days=0", auth=NADIA).status_code == 422
