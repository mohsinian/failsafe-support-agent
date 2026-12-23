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
from app.setup_db import setup_database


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


@pytest.fixture(scope="module")
def app_pool(owner_url):
    """The app's own pool, pointed at the test database."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings, "database_url", owner_url)
        db.open_pool()
        yield db.customer_pool
        db.close_pool()
