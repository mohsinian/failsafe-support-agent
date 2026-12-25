"""A throwaway database for the tests that need a real Postgres.

The tests create a database of their own on the server named by
TEST_DATABASE_URL (or DATABASE_URL), and drop it afterwards. They never read or
change an existing database's data.
"""

import os
import uuid

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from app import db
from app.config import settings
from app.main import app, get_understander
from app.setup_db import load_orders, setup_database
from app.understanding import Understanding
from tests.providers import ScriptedModels, ScriptedProvider


@pytest.fixture(scope="session", autouse=True)
def no_real_models():
    """A developer's .env may hold real keys or a webhook secret. Tests must
    never use the keys, and must not depend on the secret."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings, "gemini_api_key", "")
        patch.setattr(settings, "zai_api_key", "")
        patch.setattr(settings, "elevenlabs_api_key", "")
        patch.setattr(settings, "webhook_secret", "")
        yield


class HiddenUrl(str):
    """A connection string that a failing test prints without its password."""

    def __repr__(self) -> str:
        return "'<database url>'"


@pytest.fixture(scope="session")
def owner_url():
    server = HiddenUrl(os.environ.get("TEST_DATABASE_URL") or settings.database_url)
    if not server:
        pytest.skip("no Postgres: set TEST_DATABASE_URL or DATABASE_URL")
    name = f"failsafe_test_{uuid.uuid4().hex[:10]}"
    database = sql.Identifier(name)
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(database))
    try:
        url = HiddenUrl(make_conninfo(server, dbname=name))
        setup_database(url)
        yield url
    finally:
        with psycopg.connect(server, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(database))


class ScriptedModel:
    """A fake model: the test says what it "understands" from each message.

    It can be told anything, including things a hostile model might say.
    """

    name = "scripted"

    def __init__(self):
        self.script: dict[str, dict | Exception] = {}

    def understand(self, message, orders, policy_text):
        result = self.script[message]
        if isinstance(result, Exception):
            raise result
        return Understanding(**result)


def reset_data(owner_url: str) -> None:
    """Forget every message and reload the orders, so a case starts clean."""
    with psycopg.connect(owner_url) as conn:
        conn.execute("TRUNCATE events, conversations, refunds, handovers, photos, audit_log, llm_calls, orders")
        load_orders(conn)


@pytest.fixture
def model(app_pool, owner_url):
    """Fresh data, and a scripted model in place of the real one."""
    reset_data(owner_url)
    fake = ScriptedModel()
    app.dependency_overrides[get_understander] = lambda: fake
    yield fake
    app.dependency_overrides.clear()


@pytest.fixture(scope="module")
def app_pool(owner_url):
    """The app's own pools, pointed at the test database."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings, "database_url", owner_url)
        db.open_pool()
        yield db.customer_pool
        db.close_pool()


def add_refunds(owner_url: str, count: int, state: str = "approved", tenant: str = "bytekart") -> list[int]:
    """Made-up orders, each with a refund in `state`. Returns the refund numbers."""
    with psycopg.connect(owner_url) as conn:
        # One statement, so that 200 refunds do not mean 400 trips to the database.
        rows = conn.execute(
            """
            WITH new_orders AS (
                INSERT INTO orders (tenant, order_id, phone, item, qty, total_bdt, status, payment)
                SELECT %s, %s || n, '+8801700000000', 'test item', 1, 100 + n, 'delivered', 'bKash'
                FROM generate_series(0, %s - 1) AS n
                RETURNING tenant, order_id, total_bdt
            )
            INSERT INTO refunds (tenant, order_id, amount_bdt, state, reason, idempotency_key, event_id)
            SELECT tenant, order_id, total_bdt, %s, 'test', 'refund:' || tenant || ':' || order_id, 'test'
            FROM new_orders
            RETURNING id
            """,
            (tenant, f"TEST-{uuid.uuid4().hex[:8]}-", count, state),
        ).fetchall()
    return sorted(refund_id for (refund_id,) in rows)


@pytest.fixture
def clean(app_pool, owner_url):
    """Fresh data, for tests that work on refunds directly."""
    reset_data(owner_url)
    return owner_url


@pytest.fixture
def model_server(monkeypatch):
    """The real model code, pointed at a stand-in for both APIs."""
    fake = ScriptedModels()
    # Every setting the tests rely on, so a developer's .env cannot change the result.
    for name, value in {
        "gemini_api_key": "test-key", "gemini_model": "gemini-3.5-flash-lite",
        "gemini_url": fake.url, "gemini_timeout_seconds": 0.5,
        "zai_api_key": "test-key", "zai_model": "glm-5.3-flash",
        "zai_url": fake.url, "zai_timeout_seconds": 0.5,
        "elevenlabs_api_key": "test-key", "elevenlabs_model": "scribe_v3",
        "elevenlabs_url": fake.url, "transcribe_timeout_seconds": 0.5,
        "llm_daily_budget_usd": 1.0,
    }.items():
        monkeypatch.setattr(settings, name, value)
    yield fake
    fake.close()


@pytest.fixture
def provider(monkeypatch):
    """A scripted payment provider, with payments pointed at it and no waiting."""
    fake = ScriptedProvider()
    monkeypatch.setattr(settings, "payments_url", fake.url)
    monkeypatch.setattr(settings, "payment_timeout_seconds", 0.5)
    monkeypatch.setattr(settings, "refund_retry_base_seconds", 0)
    yield fake
    fake.close()
