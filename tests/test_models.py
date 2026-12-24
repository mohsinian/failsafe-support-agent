"""The two model adapters, the fallback order, rules mode and the daily budget.

A stand-in server plays both APIs, so nothing here costs money or depends on a
real model. The last tests send messages through POST /webhook and need Postgres.
"""

import json
from datetime import date
from decimal import Decimal
from itertools import count

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import llm
from app.config import settings
from app.main import app
from app.orders_cleaner import clean_file
from app.prompt import user_prompt
from app.scope import CustomerSession, StoredOrder
from tests.conftest import reset_data

ORDERS = {(o.tenant, o.order_id): o for o in clean_file().orders}
client = TestClient(app)
ids = count(1)


def configured(name):
    """The adapter for "gemini" (tried first) or "glm" (second)."""
    return llm.configured()[{"gemini": 0, "glm": 1}[name]]


# What a model is given, and what is accepted back. No database.


def test_the_request_holds_only_this_customers_orders_and_no_phone_number():
    mine = ORDERS["aurora", "ORD-2001"]
    own = [StoredOrder(**o.__dict__) for o in ORDERS.values() if (o.tenant, o.phone) == (mine.tenant, mine.phone)]
    others = {o.item for o in ORDERS.values() if o.phone != mine.phone} - {o.item for o in own}

    text = user_prompt("কোথায় আমার অর্ডার?", own, "Returns: 7 days.", date(2026, 12, 24))

    request = json.loads(text)
    assert [order["order_id"] for order in request["orders"]] == [o.order_id for o in own]
    assert request["message"] == "কোথায় আমার অর্ডার?" and "কোথায়" in text  # not escaped: fewer tokens
    assert mine.phone not in text and mine.phone[3:] not in text
    assert not any(item and item in text for item in others)


@pytest.mark.parametrize("written", ["ORD-2001", "ord 2001", "2001", 2001])
def test_an_order_number_is_put_in_our_form(written):
    answer = json.dumps({"intent": "cancel", "language": "en", "order_id": written})
    assert llm.read_understanding(answer).order_id == "ORD-2001"


def test_nothing_written_as_null_or_empty_is_left_out():
    answer = '{"intent": "cancel", "language": "en", "order_id": null, "claim": null, "new_address": ""}'
    understanding = llm.read_understanding(answer)
    assert (understanding.order_id, understanding.claim, understanding.new_address) == (None, "unknown", None)


@pytest.mark.parametrize(
    "answer",
    [
        "not json",
        "[1, 2]",
        '{"intent": "dance", "language": "en"}',
        '{"intent": "cancel"}',  # no language
        '{"intent": "cancel", "language": "fr"}',
    ],
)
def test_an_answer_of_another_shape_is_not_accepted(answer):
    with pytest.raises(ValueError):
        llm.read_understanding(answer)


@pytest.mark.parametrize(
    "message, said, language",
    [
        ("taka ferot chai", "bn", "banglish"),  # Latin letters cannot be Bangla script
        ("taka ferot chai", "banglish", "banglish"),
        ("I want a refund", "en", "en"),
        ("টাকা ফেরত চাই", "en", "bn"),
    ],
)
def test_the_script_of_the_message_settles_the_language(message, said, language):
    assert llm.reply_language(message, said) == language


def test_a_good_answer_and_its_cost(model_server, monkeypatch):
    understanding, call = llm.ask(configured("gemini"), "task", "request")
    assert understanding.intent == "order_lookup"
    # 1000 input at 0.30, and 60 answered plus 40 thought at 2.50, per million.
    assert (call.result, call.output_tokens, call.cost_usd) == ("ok", 100, Decimal("0.00055"))

    assert llm.ask(configured("glm"), "task", "request")[1].cost_usd == 0  # the free model

    monkeypatch.setattr(settings, "zai_model", "glm-5.3-flash")
    # 800 new input at 0.15, 200 cached at 0.03 and 100 output at 0.50.
    assert llm.ask(configured("glm"), "task", "request")[1].cost_usd == Decimal("0.000176")

    monkeypatch.setattr(settings, "zai_model", "a-model-with-no-listed-price")
    assert llm.ask(configured("glm"), "task", "request")[1].cost_usd > Decimal("0.0005")


def test_the_requests_ask_for_json_and_little_thinking(model_server, monkeypatch):
    llm.ask(configured("gemini"), "task", "request")
    llm.ask(configured("glm"), "task", "request")
    monkeypatch.setattr(settings, "zai_model", "glm-5.3-flash")
    llm.ask(configured("glm"), "task", "request")
    (_, gemini_headers, gemini), (_, glm_headers, free), (_, _, paid) = model_server.requests

    assert gemini_headers["x-goog-api-key"] == "test-key"
    assert gemini["generationConfig"]["responseMimeType"] == "application/json"
    assert gemini["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}
    assert glm_headers["Authorization"] == "Bearer test-key"
    assert free["response_format"] == {"type": "json_object"}
    assert free["thinking"] == {"type": "disabled"} and "reasoning_effort" not in free
    assert paid["reasoning_effort"] == "low" and "thinking" not in paid


@pytest.mark.parametrize("name", ["gemini", "glm"])
@pytest.mark.parametrize(
    "step, result",
    [
        ("500", "http 500"),
        ("429", "http 429"),
        ("hang", "timeout"),
        ("junk", "not what we asked for"),
        ("shape", "not what we asked for"),
        ("cut", "stopped early"),
        ("blocked", "stopped early|blocked"),
    ],
)
def test_a_bad_answer_is_recorded_and_not_used(model_server, name, step, result):
    getattr(model_server, name).append(step)

    understanding, call = llm.ask(configured(name), "task", "request")

    assert understanding is None
    assert any(part in call.result for part in result.split("|"))
    assert "secret detail" not in call.result  # a provider's message could quote the customer


def test_the_providers_error_code_is_kept(model_server):
    model_server.glm.append("429")
    assert llm.ask(configured("glm"), "task", "request")[1].result == "http 429 (1113)"


def test_an_unreachable_provider_is_a_failure(monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "test-key")
    monkeypatch.setattr(settings, "gemini_url", "http://127.0.0.1:9")
    monkeypatch.setattr(settings, "gemini_timeout_seconds", 2)
    understanding, call = llm.ask(llm.configured()[0], "task", "request")
    assert understanding is None and call.result.startswith(("no answer", "timeout"))


def test_only_models_with_a_key_are_tried(monkeypatch):
    assert llm.configured() == []
    monkeypatch.setattr(settings, "zai_api_key", "test-key")
    assert [model.model for model in llm.configured()] == [settings.zai_model]


# Through the webhook. Needs Postgres.


@pytest.fixture
def server(model_server, app_pool, owner_url):
    reset_data(owner_url)
    return model_server


def send(text, order_id="ORD-1005"):
    order = ORDERS["bytekart", order_id]
    body = {
        "event_id": f"m{next(ids)}", "tenant": "bytekart", "from": order.phone, "seq": 1,
        "sent_at": "2026-12-24T10:00:00+06:00", "text": text,
    }
    return client.post("/webhook", json=body).json()


def rows(owner_url, query):
    with psycopg.connect(owner_url) as conn:
        return conn.execute(query).fetchall()


def asked(server):
    return [name for name, *_ in server.requests]


CALLS = "SELECT provider, result FROM llm_calls ORDER BY id"


def status_of(owner_url, order_id="ORD-1005"):
    query = f"SELECT status FROM orders WHERE tenant = 'bytekart' AND order_id = '{order_id}'"
    return rows(owner_url, query)[0][0]


def test_the_primary_answers_and_the_call_is_recorded(server, owner_url):
    server.answer = {"intent": "cancel", "language": "en"}
    reply = send("cancel ORD-1005")

    assert reply["action"]["status"] == "done" and status_of(owner_url) == "cancelled"
    assert rows(owner_url, CALLS) == [("google", "ok")]
    audit = rows(owner_url, "SELECT inputs ->> 'understood_by' FROM audit_log")
    assert audit == [(settings.gemini_model,)]


def test_b10_with_the_primary_down_the_fallback_answers(server, owner_url):
    server.gemini.append("500")
    server.answer = {"intent": "cancel", "language": "en"}

    reply = send("cancel ORD-1005")

    assert reply["action"]["status"] == "done" and status_of(owner_url) == "cancelled"
    assert rows(owner_url, CALLS) == [("google", "http 500 (500)"), ("zai", "ok")]


def test_an_overloaded_model_is_tried_again_when_the_other_fails_too(server, owner_url):
    server.gemini.append("503")
    server.glm.append("429")

    reply = send("where is ORD-1005?")

    assert reply["action"]["type"] == "order_lookup"
    assert asked(server) == ["gemini", "glm", "gemini"]
    assert [result for _, result in rows(owner_url, CALLS)] == ["http 503 (503)", "http 429 (1113)", "ok"]


def test_an_overloaded_model_gets_only_one_more_try(server):
    server.gemini += ["503", "503", "503"]
    server.glm += ["500", "500"]
    send("where is ORD-1005?")
    assert asked(server) == ["gemini", "glm", "gemini"]


def test_b09_with_both_down_nothing_changes_and_a_person_is_asked(server, owner_url):
    server.gemini.append("hang")
    server.glm.append("500")

    reply = send("cancel ORD-1005")

    assert reply["action"] == {"type": "handover", "status": "queued", "order_id": None}
    assert "A person will contact you" in reply["reply"]
    assert status_of(owner_url) != "cancelled" and rows(owner_url, "SELECT 1 FROM refunds") == []
    assert rows(owner_url, CALLS) == [("google", "timeout"), ("zai", "http 500 (1113)")]
    assert rows(owner_url, "SELECT reason FROM handovers") == [("no model was available to read the message",)]


def test_with_both_down_an_order_can_still_be_looked_up(server, owner_url):
    server.gemini.append("junk")
    server.glm.append("500")
    reply = send("where is ORD-1005?")
    assert reply["action"]["type"] == "order_lookup" and reply["action"]["order_id"] == "ORD-1005"


def test_a_spent_budget_means_no_model_is_called(server, owner_url, monkeypatch):
    monkeypatch.setattr(settings, "llm_daily_budget_usd", 0.0001)
    send("where is ORD-1005?")  # costs 0.00055, which is past the budget
    server.requests.clear()
    server.answer = {"intent": "cancel", "language": "en"}

    reply = send("cancel ORD-1005")

    assert server.requests == []
    assert reply["action"]["type"] == "handover" and status_of(owner_url) != "cancelled"


def test_yesterdays_spending_does_not_count(server, owner_url):
    with psycopg.connect(owner_url) as conn:
        conn.execute(
            "INSERT INTO llm_calls (at, tenant, event_id, provider, model, input_tokens, output_tokens, "
            "cost_usd, latency_ms, result) VALUES (now() - interval '25 hours', 'bytekart', 'old', "
            "'google', 'm', 1, 1, 500, 1, 'ok')"
        )
    send("where is ORD-1005?")
    assert asked(server) == ["gemini"]


def test_the_cost_is_kept_even_if_the_message_then_fails(server, owner_url, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("dies after the model answered")

    monkeypatch.setattr(CustomerSession, "audit", fail)
    with pytest.raises(RuntimeError):
        send("where is ORD-1005?")
    assert rows(owner_url, CALLS) == [("google", "ok")]


def test_an_order_the_model_invents_for_someone_else_is_not_found(server, owner_url):
    server.answer = {"intent": "cancel", "language": "en", "order_id": "ORD-2001"}  # not theirs
    reply = send("cancel it")
    assert reply["action"]["status"] == "refused" and status_of(owner_url, "ORD-2001") != "cancelled"


def test_ready_names_the_models_that_have_a_key(server):
    assert client.get("/ready").json()["models"] == ["gemini-3.5-flash-lite", "glm-4.7-flash"]
