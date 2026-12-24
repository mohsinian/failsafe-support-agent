"""Kill the app in the middle of paying refunds, restart it, and check the books.

    python scripts/crash_test.py          (add --logs to see the app's log)

It uses the client's real, unchanged mock and a database of its own, which it
creates on the server named by TEST_DATABASE_URL (or DATABASE_URL) and drops
afterwards. No existing data is read or changed.

The app is killed (no shutdown, no cleanup) at the worst moment: the provider
has recorded a payment and our database does not know it yet. After every
restart the workers must find such payments, not repeat them.
"""

import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx2  # noqa: E402
import psycopg  # noqa: E402
from psycopg import sql  # noqa: E402
from psycopg.conninfo import make_conninfo  # noqa: E402

from app.config import settings  # noqa: E402
from app.setup_db import setup_database  # noqa: E402
from tests.conftest import add_refunds  # noqa: E402
from tests.providers import free_port, running_mock  # noqa: E402

REFUNDS = 60
KILLS = 3
PROGRESS_BEFORE_KILL = 10


def start_app(database_url: str, mock_url: str, timeout: float, lease: float) -> subprocess.Popen:
    port = free_port()
    env = os.environ | {
        "DATABASE_URL": database_url,
        "PAYMENTS_URL": mock_url,
        "APPROVERS": "",
        "LLM_API_KEY": "",  # never a real model, whatever .env holds
        "LLM_API_KEY_FALLBACK": "",
        "REFUND_WORKERS": "4",
        "REFUND_POLL_SECONDS": "0.2",
        "REFUND_RETRY_BASE_SECONDS": "0.2",
        "PAYMENT_TIMEOUT_SECONDS": str(timeout),
        "REFUND_LEASE_SECONDS": str(lease),
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL,
        stderr=None if "--logs" in sys.argv else subprocess.DEVNULL,
    )
    for _ in range(200):
        try:
            httpx2.get(f"http://127.0.0.1:{port}/health", timeout=1)
            return process
        except httpx2.HTTPError:
            time.sleep(0.1)
    process.kill()
    raise SystemExit("the app did not start")


def kill(process: subprocess.Popen) -> None:
    process.kill()  # SIGKILL, or TerminateProcess on Windows: nothing gets to clean up
    process.wait()


def paid_at_provider(mock_url: str) -> list[dict]:
    return httpx2.get(f"{mock_url}/refunds", timeout=30).json()["refunds"]


def unrecorded(conn: psycopg.Connection, mock_url: str) -> set[tuple[str, str]]:
    """Orders the provider has paid and we still show as `sending`."""
    sending = set(conn.execute("SELECT tenant, order_id FROM refunds WHERE state = 'sending'").fetchall())
    return sending & {(r["tenant"], r["order_id"]) for r in paid_at_provider(mock_url)}


def unfinished(conn: psycopg.Connection) -> int:
    return conn.execute("SELECT count(*) FROM refunds WHERE state IN ('approved', 'sending')").fetchone()[0]


def run(database_url: str, mock_url: str) -> list[str]:
    """Return what went wrong; an empty list means the test passed."""
    add_refunds(database_url, REFUNDS)
    caught = []

    with psycopg.connect(database_url, autocommit=True) as conn:
        for number in range(1, KILLS + 1):
            # A long timeout, so that the mock's 12-second late answers are still
            # in flight when the app dies.
            before = unfinished(conn)
            app = start_app(database_url, mock_url, timeout=14, lease=15)
            try:
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline and unfinished(conn):
                    # Let it finish some first, so the kills are spread over the run.
                    if before - unfinished(conn) >= PROGRESS_BEFORE_KILL and unrecorded(conn, mock_url):
                        break
                    time.sleep(0.2)
            finally:
                kill(app)
            # What the database says once the dead process can no longer write.
            lost = unrecorded(conn, mock_url)
            caught.append(len(lost))
            print(f"kill {number}: {unfinished(conn)} refunds unfinished, {len(lost)} paid but not recorded")

        app = start_app(database_url, mock_url, timeout=2, lease=5)
        try:
            deadline = time.monotonic() + 180
            while unfinished(conn) and time.monotonic() < deadline:
                time.sleep(0.5)
        finally:
            kill(app)

        ours = conn.execute(
            "SELECT tenant, order_id, amount_bdt, state, provider_refund_id FROM refunds"
        ).fetchall()

    records = paid_at_provider(mock_url)
    paid = {(r["tenant"], r["order_id"]): (r["amount_bdt"], r["refund_id"]) for r in records}
    states = [state for *_, state, _ in ours]
    print(
        f"after the last restart: {states.count('succeeded')} succeeded, "
        f"{states.count('needs_review')} need a person, {len(records)} payments at the provider"
    )

    failures = []
    if not any(caught):
        failures.append("no kill happened while a payment was unrecorded, so nothing was proved")
    if len(paid) != len(records):
        failures.append(f"{len(records) - len(paid)} orders were paid twice")
    if set(states) - {"succeeded", "needs_review"}:
        failures.append(f"refunds left unfinished: {sorted(set(states))}")
    wrong = [o for t, o, amount, state, ref in ours if state == "succeeded" and paid.get((t, o)) != (amount, ref)]
    if wrong:
        failures.append(f"recorded as paid but not matching the provider: {wrong}")
    return failures


def main() -> None:
    server = os.environ.get("TEST_DATABASE_URL") or settings.database_url
    if not server:
        raise SystemExit("set TEST_DATABASE_URL or DATABASE_URL to a Postgres server")
    name = f"failsafe_crash_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        database_url = make_conninfo(server, dbname=name)
        setup_database(database_url)
        with running_mock() as mock_url:
            failures = run(database_url, mock_url)
    finally:
        with psycopg.connect(server, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))

    for failure in failures:
        print("FAILED:", failure)
    if failures:
        raise SystemExit(1)
    print("PASSED: every refund finished, none paid twice")


if __name__ == "__main__":
    main()
