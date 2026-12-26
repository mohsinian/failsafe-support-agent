"""The signature on /webhook: off until a secret is set, then nothing unsigned gets in.

The tests that send messages need Postgres.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from app.config import settings
from app.signature import HEADER, as_request, sign
from tests.test_cases import ORDERS, client, rows

SECRET = "test-only-secret"
CUSTOMER = ORDERS["bytekart", "ORD-1005"].phone
TEXT = "অর্ডার ORD-1005 কোথায়?"


def event(**changes):
    return {"event_id": "s1", "tenant": "bytekart", "from": CUSTOMER, "seq": 1,
            "sent_at": "2026-12-26T10:00:00+06:00", "text": TEXT, **changes}


BODY = json.dumps(event()).encode()


@pytest.fixture
def secret(monkeypatch):
    monkeypatch.setattr(settings, "webhook_secret", SECRET)


def post(body, headers):
    return client.post("/webhook", content=body, headers={"Content-Type": "application/json", **headers})


def test_the_signature_is_a_plain_hmac_sha256():
    # A well-known example, to check a sender written in any language against.
    assert sign("key", b"The quick brown fox jumps over the lazy dog") == (
        "sha256=f7bc83f430538424b13298e6aa6fb143ef4d59a14946175997479dbc2d1a3cd8")


@pytest.mark.parametrize(
    "body, headers",
    [
        (BODY, {}),
        (BODY, {HEADER: sign("not-the-secret", BODY)}),
        # A real signature, moved onto another customer's number.
        (BODY.replace(CUSTOMER.encode(), b"+8801700000000"), {HEADER: sign(SECRET, BODY)}),
        (BODY, {HEADER: sign(SECRET, BODY).removeprefix("sha256=")}),
        (BODY, {HEADER: b"sha256=\xff"}),
    ],
    ids=["unsigned", "another secret", "changed after signing", "no sha256=", "odd bytes"],
)
def test_without_the_right_signature_nothing_happens(model, secret, owner_url, body, headers):
    reply = post(body, headers)

    assert reply.status_code == 401
    assert rows(owner_url, "SELECT 1 FROM events") == []


def test_a_stranger_is_not_told_what_a_request_should_look_like(secret):
    assert client.post("/webhook", json={"anything": 1}).status_code == 401


def test_a_signed_message_is_handled_and_a_copy_of_it_does_nothing_more(model, secret):
    model.script[TEXT] = {"intent": "order_lookup", "language": "bn"}
    signed = as_request(event(), SECRET)  # what the scripts send

    first, again = client.post("/webhook", **signed), client.post("/webhook", **signed)

    assert first.status_code == again.status_code == 200
    assert "ORD-1005" in first.json()["reply"]
    assert again.json()["duplicate"] and again.json()["reply"] == first.json()["reply"]


def test_with_no_secret_nothing_is_signed():
    assert HEADER not in as_request(event(), "")["headers"]


@pytest.mark.parametrize("script", ["send_events.py", "send_voice.py", "send_photo.py"])
def test_a_sender_script_needs_only_httpx2(script):
    """The README has a reviewer install httpx2 and nothing else, so loading a
    script must not reach for any of the app's own packages."""
    load = (
        "import runpy, sys\n"
        "for name in ('fastapi', 'starlette', 'pydantic', 'pydantic_settings', 'dotenv', 'psycopg'):\n"
        "    sys.modules[name] = None\n"
        "runpy.run_path(sys.argv[1])"
    )
    path = Path(__file__).resolve().parents[1] / "scripts" / script

    run = subprocess.run([sys.executable, "-c", load, str(path)], capture_output=True, text=True)

    assert run.returncode == 0, run.stderr
