"""Caps on what comes in: size, kind, length and how often.

The first group needs no database. The rest sends messages to the webhook with a
stand-in for the models, and needs Postgres.
"""

import base64
from concurrent.futures import ThreadPoolExecutor

import anyio
import pytest
from fastapi.testclient import TestClient

from app import limits
from app.main import app
from app.pipeline import MAX_FILES_PER_10_MINUTES
from app.schemas import AUDIO_STARTS, MAX_PHOTO_BASE64, Audio
from app.voice import MAX_SECONDS
from tests.test_photos import attached
from tests.test_voice import AUDIO, ORDERS, rows, server, speak  # noqa: F401 (server is a fixture)

client = TestClient(app)


def event(**kind) -> dict:
    return {"event_id": "l0", "tenant": "bytekart", "from": "+8801700000000", "seq": 1,
            "sent_at": "2026-12-25T10:00:00+06:00", **kind}


# Size.


@pytest.mark.parametrize(
    "path, size",
    [("/webhook", limits.MAX_BODY + 1), ("/api/refunds/1/decision", limits.MAX_OTHER_BODY + 1)],
)
def test_a_request_over_the_cap_is_refused_whoever_sends_it(path, size):
    reply = client.post(path, content=b"x" * size, headers={"Content-Type": "application/json"})
    assert reply.status_code == 413  # not 401 or 422: it was never read


def test_a_request_that_does_not_declare_its_length_is_still_capped():
    chunks = (b"x" * 1_000_000 for _ in range(6))  # sent without a Content-Length
    reply = client.post("/webhook", content=chunks, headers={"Content-Type": "application/json"})
    assert reply.status_code == 413


def test_a_refused_file_is_not_sent_back():
    photo = {"mime_type": "image/jpeg", "data": "A" * (MAX_PHOTO_BASE64 + 4)}
    reply = client.post("/webhook", json=event(image=photo))
    assert reply.status_code == 422 and len(reply.content) < 500


# Kind.


@pytest.mark.parametrize("mime_type", sorted(AUDIO_STARTS))
def test_a_recording_must_start_the_way_its_type_does(mime_type):
    program = base64.b64encode(b"MZ\x90\x00 this is a program").decode()
    reply = client.post("/webhook", json=event(audio={"mime_type": mime_type, "data": program}))
    assert reply.status_code == 422

    offset, start = AUDIO_STARTS[mime_type][0]
    real = base64.b64encode(bytes(offset) + start + bytes(20)).decode()
    assert Audio(mime_type=mime_type, data=real)


@pytest.mark.parametrize("field", [{"text": "hi\x00"}, {"event_id": "a\x00", "text": "hi"},
                                   {"seq": 2**31, "text": "hi"}])
def test_what_the_database_cannot_store_is_refused(field):
    assert client.post("/webhook", json=event(**field)).status_code == 422


# Taking turns, without the app behind it.


def upload(middleware, size: int, arrives_after: float = 0) -> int:
    """Send one request of `size` bytes through the middleware. Returns the status."""
    sent = []

    async def receive():
        await anyio.sleep(arrives_after)
        return {"type": "http.request", "body": b"x" * size, "more_body": False}

    async def send(message):
        sent.append(message)

    async def run():
        scope = {"type": "http", "path": "/webhook", "method": "POST",
                 "headers": [(b"content-length", str(size).encode())]}
        try:
            await middleware(scope, receive, send)
        except limits.HTTPException as error:
            sent.append({"status": error.status_code})

    return run, sent


def test_only_a_few_files_are_handled_at_once():
    inside, most = 0, 0

    async def slow_app(scope, receive, send):
        nonlocal inside, most
        await receive()
        inside += 1
        most = max(most, inside)
        await anyio.sleep(0.05)
        inside -= 1
        await send({"status": 200})

    middleware = limits.BodyLimit(slow_app)
    uploads = [upload(middleware, limits.LARGE + 1) for _ in range(20)]

    async def all_at_once():
        async with anyio.create_task_group() as group:
            for run, _ in uploads:
                group.start_soon(run)

    anyio.run(all_at_once)

    assert most == limits.LARGE_AT_ONCE
    assert [sent[0]["status"] for _, sent in uploads] == [200] * 20  # they waited, none was lost


def test_a_file_that_arrives_too_slowly_gives_up_its_place(monkeypatch):
    monkeypatch.setattr(limits, "READ_SECONDS", 0.05)

    async def reading_app(scope, receive, send):
        await receive()

    middleware = limits.BodyLimit(reading_app)
    run, sent = upload(middleware, limits.LARGE + 1, arrives_after=1)
    anyio.run(run)

    assert sent[0]["status"] == 408 and middleware.places.value == limits.LARGE_AT_ONCE


# Length of a recording. Needs Postgres.


def test_a_long_recording_is_not_transcribed_and_needs_no_person(server, owner_url):
    server.seconds = MAX_SECONDS + 1

    reply = speak()

    assert reply["action"]["type"] == "none" and "under 2 minutes" in reply["reply"]
    assert server.requests == []  # no model was asked to listen or to read
    assert rows(owner_url, "SELECT count(*) FROM handovers") == [(0,)]
    (inputs,) = rows(owner_url, "SELECT inputs FROM audit_log WHERE actor = 'agent'")[0]
    assert inputs["not_transcribed"] == "it is too long"


def test_a_recording_whose_length_cannot_be_checked_goes_to_a_person(server, owner_url):
    server.count = ["500", "500"]

    reply = speak()

    assert reply["action"]["type"] == "handover" and server.requests == []
    assert rows(owner_url, "SELECT count(*) FROM llm_calls WHERE result LIKE 'could not measure%'") == [(2,)]


def test_one_failed_count_is_tried_again(server):
    server.count = ["503"]
    speak()
    assert server.requests[0][0] == "gemini"  # it was transcribed after all


# How often, and photos sent together. Needs Postgres.


def send_voice(number: int, order_id: str = "ORD-1005"):
    body = event(event_id=f"f{number}", audio=AUDIO, seq=number + 1)
    body["from"] = ORDERS["bytekart", order_id].phone
    return client.post("/webhook", json=body)


def test_one_number_can_send_only_so_many_files(server, owner_url):
    with ThreadPoolExecutor(8) as threads:  # at once, so that they cannot all slip through
        statuses = list(threads.map(lambda n: send_voice(n).status_code, range(MAX_FILES_PER_10_MINUTES + 4)))

    assert statuses.count(200) == MAX_FILES_PER_10_MINUTES and statuses.count(429) == 4
    accepted = statuses.index(200)
    assert send_voice(accepted).json()["duplicate"] is True  # a redelivery still gets its reply
    typed = event(event_id="typed", text="where is ORD-1005?", seq=99)
    typed["from"] = ORDERS["bytekart", "ORD-1005"].phone
    assert client.post("/webhook", json=typed).status_code == 200


def test_photos_sent_at_the_same_moment_stay_within_the_limit(server, owner_url):
    server.answer = {"intent": "refund_request", "language": "en"}
    server.latency = 0.5  # so that all of them are being looked at together
    order = ORDERS["aurora", "ORD-2001"]

    def send(number):
        body = event(event_id=f"p{number}", tenant="aurora", text="ORD-2001 is torn", image=attached(),
                     seq=number + 1)
        body["from"] = order.phone
        return client.post("/webhook", json=body).status_code

    with ThreadPoolExecutor(8) as threads:
        assert set(threads.map(send, range(8))) == {200}

    assert rows(owner_url, "SELECT count(*) FROM photos") == [(5,)]
