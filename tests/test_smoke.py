import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.schemas import Event

DATA_PACK = Path(__file__).resolve().parents[1] / "assignment" / "fde-data-pack"
SAMPLE_EVENTS = (DATA_PACK / "events.jsonl").read_text(encoding="utf-8").splitlines()

client = TestClient(app)


def test_health(monkeypatch):
    monkeypatch.delenv("RENDER_GIT_COMMIT", raising=False)
    assert client.get("/health").json() == {"status": "ok", "commit": ""}
    monkeypatch.setenv("RENDER_GIT_COMMIT", "0123456789abcdef")
    assert client.get("/health").json() == {"status": "ok", "commit": "0123456"}


def test_ready_reports_a_missing_database():
    assert client.get("/ready").status_code == 503


@pytest.mark.parametrize("line", SAMPLE_EVENTS)
def test_every_sample_event_is_valid(line):
    Event.model_validate_json(line)


def test_webhook_rejects_an_unknown_tenant():
    event = json.loads(SAMPLE_EVENTS[0]) | {"tenant": "someone-else"}
    assert client.post("/webhook", json=event).status_code == 422


def test_webhook_does_nothing_without_a_database():
    event = json.loads(SAMPLE_EVENTS[0])
    assert client.post("/webhook", json=event).status_code == 503


def test_payment_mock_is_unchanged():
    """The brief forbids editing the mock. This fails CI if anyone does."""
    digest = hashlib.sha256((DATA_PACK / "mock_payments.py").read_bytes()).hexdigest()
    assert digest == "d2b55b729164af652f1c768aebba097c509b0fcd6f4d2d1d25309ad037ac5a3e"
