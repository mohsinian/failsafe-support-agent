"""Publishing a policy while the service runs. Needs Postgres."""

from datetime import timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.orders_cleaner import clean_file
from app.policies import today_in_dhaka
from app.setup_db import sync_approvers

client = TestClient(app)

ADMIN = ("nadia", "nadia-test-token-0001")
NOT_ADMIN = ("karim", "karim-test-token-0002")
SPEC = f"{ADMIN[0]}:{ADMIN[1]}:bytekart:admin;{NOT_ADMIN[0]}:{NOT_ADMIN[1]}:bytekart"

# An order that today's ByteKart policy lets the customer cancel.
ORDER = next(o for o in clean_file().orders if (o.tenant, o.order_id) == ("bytekart", "ORD-1005"))


@pytest.fixture
def admin(model, owner_url):
    with psycopg.connect(owner_url) as conn:
        sync_approvers(conn, SPEC)
    yield model
    # Published versions would leak into other tests.
    with psycopg.connect(owner_url) as conn:
        conn.execute("DELETE FROM policy_versions WHERE created_by <> 'seed'")


def publish(effective_from, who=ADMIN, **changes):
    body = {
        "tenant": "bytekart",
        "effective_from": str(effective_from),
        "text": "Orders cannot be cancelled once placed.",
        "rules": {"cancel": {"prepaid": {"refuse": ["placed", "packed"]}}},
    } | changes
    return client.post("/api/policies", json=body, auth=who)


def cancel(model, event_id):
    model.script["cancel ORD-1005"] = {"intent": "cancel", "language": "en"}
    body = {
        "event_id": event_id, "tenant": "bytekart", "from": ORDER.phone, "seq": 1,
        "sent_at": "2026-12-21T10:00:00+06:00", "text": "cancel ORD-1005",
    }
    return client.post("/webhook", json=body).json()


def test_b11_a_policy_with_a_future_date_waits_for_that_date(admin):
    assert publish(today_in_dhaka() + timedelta(days=1)).status_code == 201
    listed = client.get("/api/policies", params={"tenant": "bytekart"}, auth=ADMIN).json()
    assert listed["in_force"] == 1 and len(listed["versions"]) == 2

    reply = cancel(admin, "before")
    assert (reply["policy_version"], reply["action"]["status"]) == (1, "done")


def test_b11_a_policy_that_starts_today_applies_to_the_next_message(admin, owner_url):
    published = publish(today_in_dhaka()).json()
    assert published["version"] == 2

    reply = cancel(admin, "after")

    assert (reply["policy_version"], reply["action"]["status"]) == (2, "refused")
    with psycopg.connect(owner_url) as conn:
        audited = conn.execute(
            "SELECT actor, outcome, policy_version FROM audit_log WHERE action = 'policy'"
        ).fetchall()
    assert audited == [("nadia", "published", 2)]


def test_only_an_admin_of_the_brand_can_publish(admin):
    today = today_in_dhaka()
    assert publish(today, NOT_ADMIN).status_code == 403
    assert publish(today, tenant="aurora").status_code == 403
    assert publish(today, ("nadia", "not-the-token-at-all")).status_code == 401


@pytest.mark.parametrize(
    "changes",
    [
        {"rules": {"cancel": {"prepayed": {"allow": ["placed"]}}}},  # misspelt
        {"rules": {"auto_refund_everything": True}},
        {"rules": {"cancel": {"prepaid": {"allow": ["delivered"]}}}},  # would refund delivered goods
        {"text": ""},
    ],
)
def test_a_policy_with_a_mistake_is_not_published(admin, owner_url, changes):
    assert publish(today_in_dhaka(), **changes).status_code == 422
    with psycopg.connect(owner_url) as conn:
        assert conn.execute("SELECT count(*) FROM policy_versions WHERE created_by <> 'seed'").fetchone() == (0,)
