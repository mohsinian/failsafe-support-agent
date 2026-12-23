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


@pytest.fixture(scope="session")
def owner_url():
    server = os.environ.get("TEST_DATABASE_URL") or settings.database_url
    if not server:
        pytest.skip("no Postgres: set TEST_DATABASE_URL or DATABASE_URL")
    name = f"failsafe_test_{uuid.uuid4().hex[:10]}"
    database = sql.Identifier(name)
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(database))
    try:
        url = make_conninfo(server, dbname=name)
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
        conn.execute("TRUNCATE events, conversations, refunds, handovers, audit_log, orders")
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
    """The app's own pool, pointed at the test database."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings, "database_url", owner_url)
        db.open_pool()
        yield db.customer_pool
        db.close_pool()
