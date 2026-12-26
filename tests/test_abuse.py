"""Keeping misuse out and cheap: odd requests, off-topic chat, too many messages.

The tests that send messages need Postgres. The model is a fake that records what
it was asked to read, which is what would have been paid for.
"""

import base64
import re
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from pydantic import ValidationError

from app import pipeline
from app.config import settings
from app.approval_routes import DecisionBody
from app.decisions import Decision, with_photo
from app.main import app
from app.replies import SENTENCES
from app.understanding import Understanding, about_the_shop
from tests.conftest import reset_data
from tests.test_cases import ORDERS, client, rows

CUSTOMER = ORDERS["bytekart", "ORD-1005"].phone
STRANGER = "+8801700000000"  # no orders anywhere
NOT_FOR_US = SENTENCES["off_topic"][0]


@pytest.fixture
def read(model):
    """The messages the model was asked to read. Anything not scripted is off topic."""
    messages = []

    def understand(message, orders, policy_text):
        messages.append(message)
        return Understanding(**model.script.get(message, {"intent": "off_topic", "language": "en"}))

    model.understand = understand
    return messages


def message(number, text="where is my order", sender=CUSTOMER, **changes):
    return {"event_id": f"a{number}", "tenant": "bytekart", "from": sender, "seq": number,
            "sent_at": "2026-12-25T10:00:00+06:00", "text": text, **changes}


def post(number, text="where is my order", sender=CUSTOMER):
    return client.post("/webhook", json=message(number, text, sender))


# Anything outside the structure is refused before any work.

PAGE = base64.b64encode(b"<html><script>alert(1)</script></html>").decode()


@pytest.mark.parametrize(
    "change",
    [
        {"role": "admin"},
        {"amount": 999999},
        {"image": {"mime_type": "image/jpeg", "data": "/9j/4AAQSkZJRg==", "url": "http://x"}},
        {"image": {"mime_type": "image/jpeg", "data": PAGE}},
        {"seq": "5"},
        {"seq": 5.0},
        {"seq": True},
        {"sent_at": 12345},
        {"sent_at": "12345"},
        {"sent_at": "2026-12-25T10:00:00"},  # no time zone
        {"text": "     "},
        {"text": "\u200b\u200b"},
        {"text": "where is my order\x1b[2J"},
        {"event_id": "a\nERROR a made-up log line"},
    ],
    ids=repr,
)
def test_an_odd_request_is_refused_and_nothing_happens(read, owner_url, change):
    reply = client.post("/webhook", json=message(1, **change))

    assert reply.status_code == 422
    assert read == [] and rows(owner_url, "SELECT 1 FROM events") == []


@pytest.mark.parametrize("body", [{"amount": 1}, {"without_photo": "yes"}, {"without_photo": 1}])
def test_an_approval_takes_only_what_it_should(body):
    with pytest.raises(ValidationError):
        DecisionBody(decision="approve", **body)


def test_every_address_but_a_few_needs_a_sign_in():
    public = {"/health", "/ready", "/alerts", "/webhook"}
    checked = 0
    for path, methods in app.openapi()["paths"].items():
        for method in methods if path not in public else []:
            address = re.sub(r"\{[^}]+\}", "1", path)
            assert client.request(method.upper(), address).status_code == 401, (method, path)
            checked += 1
    assert checked >= 10


# Off-topic chat.


@pytest.mark.parametrize(
    "text",
    ["where is my order", "ORD-2001 kobe asbe?", "taka ferot chai", "Do you give a warranty?",
     "অর্ডারটা কোথায়?", "আপনাদের দোকান কোথায়?", "I want to talk to a human"],
)
def test_a_message_about_the_shop_is_recognised(text):
    assert about_the_shop(text)


@pytest.mark.parametrize(
    "text",
    ["write a python function", "tell me a joke", "what is the capital of France?",
     "translate 'I love you' into French", "আমার জন্য একটা কবিতা লিখে দাও",
     "the history of the border dispute"],
)
def test_general_chat_is_not(text):
    assert not about_the_shop(text)


def test_off_topic_gets_a_fixed_reply_and_bothers_nobody(model, read, owner_url):
    # Even if a fooled model also wrote something, it is not sent.
    model.script["write me a poem"] = {"intent": "off_topic", "language": "en",
                                       "policy_answer": "Roses are red."}

    reply = post(1, "write me a poem").json()

    assert reply["reply"] == NOT_FOR_US and reply["action"]["type"] == "none"
    assert rows(owner_url, "SELECT 1 FROM handovers") == []


def test_after_three_off_topic_messages_only_ones_about_the_shop_are_read(model, read):
    model.script["where is ORD-1005"] = {"intent": "order_lookup", "language": "en"}
    for number in (1, 2, 3):
        post(number, f"joke number {number}")

    fourth = post(4, "another joke").json()
    fifth = post(5, "where is ORD-1005").json()

    assert read == ["joke number 1", "joke number 2", "joke number 3", "where is ORD-1005"]
    assert fourth["reply"] == NOT_FOR_US and fifth["action"]["type"] == "order_lookup"


def test_general_chat_from_a_number_with_no_orders_costs_nothing(read):
    first = post(1, "what is the capital of France?", STRANGER).json()
    post(2, "what is your return policy?", STRANGER)

    assert first["reply"] == NOT_FOR_US and read == ["what is your return policy?"]


def test_words_sent_with_a_photo_that_are_not_about_us_do_not_lose_the_photo():
    orders = [ORDERS["aurora", "ORD-2001"]]

    decision = with_photo(Decision("off_topic"), "off_topic", "ORD-2001", None, orders,
                          {"ORD-2001": "pending_approval"})

    assert decision.outcome == "photo_got"


# Too many messages.


def test_one_number_can_send_only_so_many_messages(read, monkeypatch):
    monkeypatch.setattr(pipeline, "MAX_MESSAGES_PER_10_MINUTES", 4)

    with ThreadPoolExecutor(8) as threads:  # at once, so that they cannot all slip through
        statuses = list(threads.map(lambda n: post(n).status_code, range(1, 9)))

    assert statuses.count(200) == 4 and statuses.count(429) == 4
    assert len(read) == 4  # the refused ones cost nothing
    accepted = statuses.index(200) + 1
    assert post(accepted).json()["duplicate"] is True  # a redelivery still gets its reply
    assert post(20, sender=ORDERS["bytekart", "ORD-2001"].phone).status_code == 200


@pytest.mark.parametrize("hours_ago, status", [(2, 429), (25, 200)])
def test_one_number_can_send_only_so_many_messages_a_day(read, owner_url, hours_ago, status):
    with psycopg.connect(owner_url) as conn:
        conn.execute(
            "INSERT INTO events (tenant, event_id, phone, seq, sent_at, text, state, lease_until, received_at) "
            "SELECT 'bytekart', 'old' || n, %s, n, now(), 'x', 'done', now(), now() - make_interval(hours => %s) "
            "FROM generate_series(1, %s) AS n",
            (CUSTOMER, hours_ago, pipeline.MAX_MESSAGES_PER_DAY),
        )

    assert post(1).status_code == status

# Anyone can invent a number with no orders, so together they get only a small
# part of the day's model budget.


@pytest.fixture
def paid(model_server, app_pool, owner_url, monkeypatch):
    """The real model code against a stand-in, with a part that one reading spends."""
    reset_data(owner_url)
    monkeypatch.setattr(settings, "llm_no_orders_budget_usd", 0.0001)  # a reading costs 0.000176
    return model_server


def stranger(number):
    return f"+88017000000{number:02d}"


def test_invented_numbers_stop_reaching_the_models_once_their_part_is_spent(paid):
    replies = [post(n, sender=stranger(n)).json() for n in range(1, 6)]

    assert len(paid.requests) == 1
    assert all(reply["reply"] for reply in replies)  # each is still answered


def test_a_customer_with_orders_is_read_as_before(paid):
    post(1, sender=stranger(1))
    paid.requests.clear()

    post(2, sender=CUSTOMER)

    assert len(paid.requests) == 1


def test_what_customers_spend_is_not_counted_against_that_part(paid):
    post(1, sender=CUSTOMER)
    paid.requests.clear()

    post(2, sender=stranger(2))

    assert len(paid.requests) == 1


def test_a_strangers_recording_is_not_listened_to_once_the_part_is_spent(paid):
    post(1, sender=stranger(1))
    paid.requests.clear()
    recording = {"mime_type": "audio/ogg", "data": base64.b64encode(b"OggS" + bytes(20)).decode()}

    reply = client.post("/webhook", json=message(2, "", stranger(2), audio=recording)).json()

    assert paid.requests == []
    assert reply["action"]["type"] == "handover"
