"""No customer and no brand can see or change another's data. Needs Postgres."""

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import errors
from psycopg_pool import ConnectionPool

from app import db
from app.config import settings
from app.db import CUSTOMER_ROLE, OPS_ROLE, role_url
from app.main import app
from app.orders_cleaner import clean_file
from app.policy_seeds import SEEDS
from app.scope import CustomerScope, customer_session
from app.setup_db import setup_database
from tests.conftest import reset_data

ORDERS = clean_file().orders

# This number has orders with Aurora and with GreenLeaf.
SHARED = "+8801711000001"
AURORA = CustomerScope("aurora", SHARED)


def orders_of(scope: CustomerScope) -> set[tuple[str, str]]:
    return {(o.tenant, o.order_id) for o in ORDERS if (o.tenant, o.phone) == (scope.tenant, scope.phone)}


@pytest.fixture(scope="module", autouse=True)
def loaded_data_only(owner_url):
    """These tests compare whole tables; other files add made-up orders."""
    reset_data(owner_url)


@pytest.mark.parametrize("tenant", ["aurora", "greenleaf"])
def test_a_raw_select_returns_only_that_customers_rows(app_pool, tenant):
    scope = CustomerScope(tenant, SHARED)
    assert orders_of(scope)
    with customer_session(scope) as session:
        rows = session.conn.execute("SELECT tenant, order_id FROM orders").fetchall()
        brands = session.conn.execute("SELECT DISTINCT tenant FROM policy_versions").fetchall()
    assert set(rows) == orders_of(scope)
    assert brands == [(tenant,)]


def test_without_a_scope_nothing_is_visible(app_pool):
    with app_pool.connection() as conn:
        assert conn.execute("SELECT * FROM orders").fetchall() == []
        assert conn.execute("SELECT * FROM policy_versions").fetchall() == []


def test_the_scope_ends_with_its_transaction(owner_url, monkeypatch):
    # A pool of exactly one, so the second use is certainly the same connection.
    with ConnectionPool(role_url(owner_url, CUSTOMER_ROLE), min_size=1, max_size=1) as pool:
        monkeypatch.setattr(db, "customer_pool", pool)
        with customer_session(AURORA) as session:
            first = session.conn.execute("SELECT pg_backend_pid()").fetchone()
        with pool.connection() as conn:
            assert conn.execute("SELECT pg_backend_pid()").fetchone() == first
            assert conn.execute("SELECT * FROM orders").fetchall() == []


def test_another_customers_order_reads_like_one_that_does_not_exist(app_pool):
    # ByteKart's ORD-2001 belongs to someone else (sample event e06).
    with customer_session(CustomerScope("bytekart", SHARED)) as session:
        assert session.order("ORD-2001") is None
        assert session.order("ORD-9999") is None
    # GreenLeaf asking for this number's own Aurora order finds nothing either.
    with customer_session(CustomerScope("greenleaf", SHARED)) as session:
        assert session.order("ORD-2001") is None
    with customer_session(AURORA) as session:
        order = session.order("ORD-2001")
    assert (order.tenant, order.total_bdt) == ("aurora", 6800)


def test_an_update_with_no_filter_reaches_only_the_customers_own_orders(app_pool):
    with customer_session(AURORA) as session:
        changed = session.conn.execute("UPDATE orders SET status = 'cancelled'").rowcount
        assert changed == len(orders_of(AURORA))
        raise psycopg.Rollback()


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE orders SET total_bdt = 1",
        "UPDATE orders SET phone = '+8801700000000'",
        "DELETE FROM orders",
        "INSERT INTO orders (tenant, order_id, phone) VALUES ('aurora', 'ORD-1', '+8801711000001')",
        "UPDATE policy_versions SET text = 'anything'",
        "INSERT INTO policy_versions VALUES ('aurora', 9, '2026-01-01', 'x', '{}', 'x')",
        "SELECT * FROM audit_log",
        "DELETE FROM audit_log",
    ],
)
def test_the_customer_role_is_not_allowed_to(app_pool, statement):
    with pytest.raises(errors.InsufficientPrivilege):
        with customer_session(AURORA) as session:
            session.conn.execute(statement)


def test_the_customer_role_can_write_audit_records_for_its_own_brand_only(app_pool):
    insert = "INSERT INTO audit_log (tenant, actor, action, outcome) VALUES (%s, 'test', 'test', 'test')"
    with customer_session(AURORA) as session:
        session.conn.execute(insert, ("aurora",))
        raise psycopg.Rollback()
    with pytest.raises(errors.InsufficientPrivilege):
        with customer_session(AURORA) as session:
            session.conn.execute(insert, ("bytekart",))


NEW_REFUND = (
    "INSERT INTO refunds (tenant, order_id, amount_bdt, state, reason, idempotency_key, event_id) "
    "VALUES ('aurora', %s, %s, %s, 'test', 'test', 'test')"
)


@pytest.mark.parametrize(
    "order_id, amount, state",
    [
        ("ORD-2001", 6800, "approved"),  # above BDT 2,000 needs a person
        ("ORD-2001", 99999, "pending_approval"),  # not the order's total
        ("ORD-2001", 6800, "succeeded"),  # cannot claim it was paid
        ("ORD-2002", 1450, "pending_approval"),  # someone else's order
    ],
)
def test_the_database_refuses_a_refund_the_rules_do_not_allow(app_pool, order_id, amount, state):
    with pytest.raises(errors.InsufficientPrivilege):
        with customer_session(AURORA) as session:
            session.conn.execute(NEW_REFUND, (order_id, amount, state))


def test_the_customer_role_can_ask_for_a_refund_but_never_change_one(app_pool):
    with customer_session(AURORA) as session:
        session.conn.execute(NEW_REFUND, ("ORD-2001", 6800, "pending_approval"))
        with pytest.raises(errors.InsufficientPrivilege):
            session.conn.execute("UPDATE refunds SET state = 'approved'")
        raise psycopg.Rollback()


def test_the_operations_role_sees_every_order_and_cannot_rewrite_history(owner_url):
    with psycopg.connect(role_url(owner_url, OPS_ROLE), autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM orders").fetchone() == (len(ORDERS),)
        for statement in ("UPDATE orders SET total_bdt = 1", "DELETE FROM audit_log",
                          "UPDATE policy_versions SET text = 'x'"):
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(statement)


def test_the_app_roles_own_nothing_and_cannot_bypass_row_level_security(owner_url):
    with psycopg.connect(owner_url) as conn:
        roles = conn.execute(
            """
            SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb,
                   (SELECT count(*) FROM pg_class WHERE relowner = r.oid),
                   (SELECT count(*) FROM pg_auth_members WHERE member = r.oid)
            FROM pg_roles r
            WHERE rolname IN ('agent_customer', 'agent_ops')
            ORDER BY rolname
            """
        ).fetchall()
    assert roles == [
        ("agent_customer", False, False, False, False, 0, 0),
        ("agent_ops", False, False, False, False, 0, 0),
    ]


def test_every_table_has_row_level_security_forced(owner_url):
    """Also catches a table added later without it."""
    with psycopg.connect(owner_url) as conn:
        unprotected = conn.execute(
            """
            SELECT relname FROM pg_class
            WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'
              AND relname <> 'schema_migrations'
              AND NOT (relrowsecurity AND relforcerowsecurity)
            """
        ).fetchall()
    assert unprotected == []


def test_setting_up_again_changes_nothing(owner_url):
    where = "WHERE tenant = 'bytekart' AND order_id = 'ORD-2001'"
    with psycopg.connect(owner_url, autocommit=True) as conn:
        conn.execute(f"UPDATE orders SET status = 'cancelled', cancelled_by_event = 'e99' {where}")

        assert setup_database(owner_url) == []  # no migration runs twice

        # The restart did not undo the cancellation or add a second copy of anything.
        assert conn.execute(f"SELECT status, cancelled_by_event FROM orders {where}").fetchone() == ("cancelled", "e99")
        assert conn.execute("SELECT count(*) FROM orders").fetchone() == (len(ORDERS),)
        assert conn.execute("SELECT count(*) FROM policy_versions").fetchone() == (len(SEEDS),)
        conn.execute(f"UPDATE orders SET status = 'shipped', cancelled_by_event = NULL {where}")


def test_the_loaded_orders_are_the_cleaned_ones(owner_url):
    with psycopg.connect(owner_url) as conn:
        rows = conn.execute("SELECT tenant, order_id, phone, total_bdt, status FROM orders").fetchall()
    assert set(rows) == {(o.tenant, o.order_id, o.phone, o.total_bdt, o.status) for o in ORDERS}


def test_ready_answers_once_the_app_role_can_reach_the_tables(app_pool, monkeypatch):
    # A payment provider that is down does not make the service unready.
    monkeypatch.setattr(settings, "payments_url", "http://127.0.0.1:9")
    expected = {"database": "ok", "payments": "unreachable", "models": [], "voice": []}
    assert TestClient(app).get("/ready").json() == expected
