"""Prepare the database: `python -m app.setup_db`.

Runs with the owner's DATABASE_URL before the app starts. It is safe to run any
number of times: a migration is applied once, and rows are only ever inserted,
so a restart never undoes a cancellation or a policy change. Everything happens
in one transaction: if any step fails, nothing changes and the app does not
start, so the host keeps the previous version running.
"""

from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from app.approvers import parse_approvers, token_hash
from app.config import settings
from app.db import CUSTOMER_ROLE, OPS_ROLE, role_password
from app.orders_cleaner import clean_file
from app.policy_seeds import SEEDS

MIGRATIONS = Path(__file__).resolve().parent / "migrations"
# Any fixed number. Two copies of the app starting together take turns.
SETUP_LOCK = 4_810_001


def apply_migrations(conn: psycopg.Connection) -> list[str]:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
    )
    done = {name for (name,) in conn.execute("SELECT name FROM schema_migrations")}
    applied = []
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name not in done:
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
            applied.append(path.name)
    return applied


def set_role_passwords(conn: psycopg.Connection, owner_url: str) -> None:
    for role in (CUSTOMER_ROLE, OPS_ROLE):
        # ALTER ROLE takes no query parameters, so the value is quoted by psycopg.
        conn.execute(
            sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(role_password(owner_url, role))
            )
        )


def load_orders(conn: psycopg.Connection) -> None:
    with conn.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO orders (tenant, order_id, phone, item, qty, total_bdt,
                                order_date, status, payment, review_reasons)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant, order_id) DO NOTHING
            """,
            [
                (o.tenant, o.order_id, o.phone, o.item, o.qty, o.total_bdt,
                 o.order_date, o.status, o.payment, list(o.review_reasons))
                for o in clean_file().orders
            ],
        )


def seed_policies(conn: psycopg.Connection) -> None:
    with conn.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO policy_versions (tenant, version, effective_from, text, rules, created_by)
            VALUES (%s, %s, %s, %s, %s, 'seed')
            ON CONFLICT (tenant, version) DO NOTHING
            """,
            [
                (p.tenant, p.version, p.effective_from, p.text,
                 Jsonb(p.rules.model_dump(exclude_none=True)))
                for p in SEEDS
            ],
        )


def sync_approvers(conn: psycopg.Connection, spec: str) -> None:
    """Make the approver list match the APPROVERS setting. Unset: leave it as it is."""
    approvers = parse_approvers(spec)
    if not approvers:
        return
    conn.execute("DELETE FROM approvers")
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO approvers (name, token_hash, brands, is_admin) VALUES (%s, %s, %s, %s)",
            [(name, token_hash(token), brands, admin) for name, token, brands, admin in approvers],
        )


def setup_database(owner_url: str) -> list[str]:
    """Return the names of the migrations that were applied this time."""
    # Leaving the block commits; an exception rolls everything back.
    with psycopg.connect(owner_url, connect_timeout=30) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (SETUP_LOCK,))
        applied = apply_migrations(conn)
        set_role_passwords(conn, owner_url)
        load_orders(conn)
        seed_policies(conn)
        sync_approvers(conn, settings.approvers)
    return applied


def main() -> None:
    if not settings.database_url:
        print("DATABASE_URL is not set, so there is no database to set up.")
        return
    applied = setup_database(settings.database_url)
    print(f"Database ready. Migrations applied now: {', '.join(applied) or 'none'}.")


if __name__ == "__main__":
    main()
