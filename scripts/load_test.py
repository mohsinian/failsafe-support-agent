"""Fifty messages at once, duplicates, and two approvers: nothing twice, nothing lost.

    python scripts/load_test.py
    python scripts/load_test.py --report load.md     (also write the numbers as markdown)

It runs the real app in its own process, on a database of its own (created on the
server named by TEST_DATABASE_URL or DATABASE_URL, and dropped afterwards), with
the client's unchanged payment mock. A stand-in plays the language model and takes
a second to answer, so nothing is charged and no real customer data is involved.

It fails if anything happened twice or was left unfinished. Times are reported,
not judged: they depend on how far the database is.
"""

import argparse
import os
import platform
import subprocess
import sys
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx2  # noqa: E402
import psycopg  # noqa: E402
from psycopg import sql  # noqa: E402
from psycopg.conninfo import conninfo_to_dict, make_conninfo  # noqa: E402

from app.config import settings  # noqa: E402
from app.setup_db import setup_database  # noqa: E402
from tests.providers import ScriptedModels, free_port, running_mock  # noqa: E402

MESSAGES = 200  # a quarter each: lookups, cancellations, refunds, asking for a person
AT_ONCE = 50
COPIES = 3  # every fourth message is delivered this many times together
MODEL_SECONDS = 1.0

ALICE = ("alice", "load-test-token-alice-0001")
BOB = ("bob", "load-test-token-bob-00000002")
# kind: brand, order status, payment, amount, what the customer writes
KINDS = {
    "lookup": ("greenleaf", "shipped", "COD", 900, "where is my order?"),
    "cancel": ("bytekart", "placed", "bKash", 1600, "please cancel my order"),
    "refund": ("aurora", "delivered", "bKash", 6800, "it arrived torn, I want a refund"),
    "person": ("aurora", "placed", "card", 1200, "let me talk to a person"),
}


def understood(message: str) -> dict:
    """What the stand-in model makes of each kind of message."""
    for word, intent in (("cancel", "cancel"), ("refund", "refund_request"), ("where", "order_lookup")):
        if word in message:
            return {"intent": intent, "language": "en"}
    return {"intent": "handover", "language": "en"}


def make_events(database_url: str) -> list[dict]:
    """One customer and one order per message, so that every message is its own."""
    events, orders = [], []
    for number in range(MESSAGES):
        kind = list(KINDS)[number % len(KINDS)]
        tenant, status, payment, total, text = KINDS[kind]
        phone, order_id = f"+88019{number:08d}", f"ORD-{900000 + number}"
        orders.append((tenant, order_id, phone, "load test item", 1, total, status, payment))
        events.append({"event_id": f"load-{number}", "tenant": tenant, "from": phone, "seq": 1,
                       "sent_at": "2026-12-24T10:00:00+06:00", "text": text, "kind": kind})
    with psycopg.connect(database_url) as conn, conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO orders (tenant, order_id, phone, item, qty, total_bdt, status, payment) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", orders)
    return events


def start_app(database_url: str, mock_url: str, model_url: str) -> tuple[subprocess.Popen, str]:
    port = free_port()
    env = os.environ | {
        "DATABASE_URL": database_url, "PAYMENTS_URL": mock_url, "APPROVERS": "", "WEBHOOK_SECRET": "",
        "ZAI_API_KEY": "stand-in", "ZAI_URL": model_url, "ZAI_MODEL": "glm-5.3-flash",
        "GEMINI_API_KEY": "",  # never a real model, whatever .env holds
        "REFUND_WORKERS": "4", "REFUND_POLL_SECONDS": "0.2", "REFUND_RETRY_BASE_SECONDS": "0.2",
        "LLM_DAILY_BUDGET_USD": "1.0",
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL,
        stderr=None if "--logs" in sys.argv else subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    for _ in range(300):
        try:
            httpx2.get(f"{url}/health", timeout=1)
            return process, url
        except httpx2.HTTPError:
            time.sleep(0.1)
    process.kill()
    raise SystemExit("the app did not start")


def deliver(client: httpx2.Client, event: dict) -> tuple[dict, float, list[int]]:
    """Send like a channel does: again until it is answered.

    Returns the answer, the seconds it took and any "not yet" statuses on the way.
    """
    body = {key: value for key, value in event.items() if key != "kind"}
    started, again = time.monotonic(), []
    for _ in range(20):
        reply = client.post("/webhook", json=body)
        if reply.status_code == 200:
            return reply.json(), time.monotonic() - started, again
        if reply.status_code not in (202, 503):  # "still working" and "send it again"
            raise AssertionError(f"{event['event_id']}: HTTP {reply.status_code}")
        again.append(reply.status_code)
        time.sleep(1)
    raise AssertionError(f"{event['event_id']}: never answered")


def percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


def run(database_url: str, app_url: str, mock_url: str) -> tuple[dict, list[str]]:
    """The measurements, and what went wrong (nothing, if it passed)."""
    events = make_events(database_url)
    deliveries = [event for number, event in enumerate(events) for _ in range(COPIES if number % 4 == 0 else 1)]
    failures = []
    client = httpx2.Client(base_url=app_url, timeout=120,
                           limits=httpx2.Limits(max_connections=AT_ONCE * 2))

    # 1. All the messages, fifty at a time, some of them several times at once.
    started = time.monotonic()
    with ThreadPoolExecutor(AT_ONCE) as threads:
        answers = list(threads.map(lambda event: (event, *deliver(client, event)), deliveries))
    message_seconds = time.monotonic() - started

    replies: dict[str, list[dict]] = {}
    for event, answer, _, _ in answers:
        replies.setdefault(event["event_id"], []).append(answer)
    for event_id, copies in replies.items():
        if sum(not copy["duplicate"] for copy in copies) > 1:
            failures.append(f"{event_id} was handled twice")
        if len({copy["reply"] for copy in copies}) != 1:
            failures.append(f"{event_id}: its copies got different replies")

    # 2. Two approvers decide every waiting refund at the same moment.
    waiting = client.get("/api/refunds", auth=ALICE).json()["refunds"]

    def both_approve(refund: dict) -> list[int]:
        with ThreadPoolExecutor(2) as pair:
            return sorted(pair.map(lambda who: client.post(
                f"/api/refunds/{refund['id']}/decision", json={"decision": "approve"}, auth=who
            ).status_code, (ALICE, BOB)))

    started_approving = time.monotonic()
    with ThreadPoolExecutor(AT_ONCE // 2) as threads:
        outcomes = Counter(tuple(codes) for codes in threads.map(both_approve, waiting))
    if set(outcomes) - {(200, 409)}:
        failures.append(f"two approvers did not give one decision each time: {dict(outcomes)}")

    # 3. Wait for the workers to pay, then check the books.
    with psycopg.connect(database_url, autocommit=True) as conn:
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline and conn.execute(
                "SELECT count(*) FROM refunds WHERE state IN ('approved', 'sending')").fetchone()[0]:
            time.sleep(1)
        payment_seconds = time.monotonic() - started_approving
        ours = conn.execute("SELECT tenant, order_id, amount_bdt, state FROM refunds").fetchall()
        done = conn.execute("SELECT count(*) FROM events WHERE state = 'done'").fetchone()[0]
        acted = conn.execute(
            "SELECT count(*) FROM audit_log WHERE actor = 'agent' AND outcome <> 'duplicate'").fetchone()[0]
        # Only those cancelled here: the client's export already holds cancelled orders.
        cancelled = conn.execute("SELECT count(*) FROM orders WHERE cancelled_by_event IS NOT NULL").fetchone()[0]

    records = httpx2.get(f"{mock_url}/refunds", timeout=60).json()["refunds"]
    paid = {(r["tenant"], r["order_id"]): r["amount_bdt"] for r in records}
    states = Counter(state for *_, state in ours)
    expected = sum(event["kind"] in ("cancel", "refund") for event in events)

    if done != MESSAGES or acted != MESSAGES:
        failures.append(f"{done} messages done and {acted} decisions, expected {MESSAGES} of each")
    if cancelled != MESSAGES // 4:
        failures.append(f"{cancelled} orders cancelled, expected {MESSAGES // 4}")
    if len(ours) != expected:
        failures.append(f"{len(ours)} refunds, expected {expected}")
    if len(paid) != len(records):
        failures.append(f"{len(records) - len(paid)} orders were paid twice")
    if set(states) - {"succeeded", "needs_review"}:
        failures.append(f"refunds left unfinished: {dict(states)}")
    for tenant, order_id, amount, state in ours:
        if state == "succeeded" and paid.get((tenant, order_id)) != amount:
            failures.append(f"{order_id} is recorded as paid but the provider disagrees")

    seconds = [taken for _, _, taken, _ in answers]
    first = [taken for _, answer, taken, _ in answers if not answer["duplicate"]]
    measured = {
        "Messages": MESSAGES,
        "Deliveries (with duplicates)": len(deliveries),
        "Sent at once": AT_ONCE,
        "Stand-in model's answer time": f"{MODEL_SECONDS:.1f} s",
        'Told "still working" (202) / "send it again" (503)': "{} / {}".format(
            sum(again.count(202) for *_, again in answers), sum(again.count(503) for *_, again in answers)),
        "All messages answered in": f"{message_seconds:.1f} s",
        "Messages per second": f"{MESSAGES / message_seconds:.1f}",
        "Reply time, median": f"{percentile(first, 0.5):.2f} s",
        "Reply time, 95th percentile": f"{percentile(first, 0.95):.2f} s",
        "Reply time, slowest delivery": f"{max(seconds):.2f} s",
        "Refunds created": len(ours),
        "Approved by two people at once": len(waiting),
        "Payments at the provider": len(records),
        "Refunds succeeded / needing a person": f"{states['succeeded']} / {states['needs_review']}",
        "Time to pay after the first approval": f"{payment_seconds:.0f} s",
    }
    return measured, failures


def main() -> None:
    parser = argparse.ArgumentParser(description="Load test.")
    parser.add_argument("--report", help="write the numbers to this file, as markdown")
    parser.add_argument("--logs", action="store_true", help="show the app's log")
    options = parser.parse_args()

    server = os.environ.get("TEST_DATABASE_URL") or settings.database_url
    if not server:
        raise SystemExit("set TEST_DATABASE_URL or DATABASE_URL to a Postgres server")
    name = f"failsafe_load_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        database_url = make_conninfo(server, dbname=name)
        settings.approvers = ";".join(f"{who}:{token}:aurora,bytekart,greenleaf" for who, token in (ALICE, BOB))
        setup_database(database_url)
        models = ScriptedModels()
        models.answer, models.latency = understood, MODEL_SECONDS
        with running_mock() as mock_url:
            app, app_url = start_app(database_url, mock_url, models.url)
            try:
                measured, failures = run(database_url, app_url, mock_url)
            finally:
                app.kill()
                app.wait()
        models.close()
    finally:
        with psycopg.connect(server, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))

    host = urlparse(f"//{conninfo_to_dict(server).get('host', 'localhost')}").hostname or "localhost"
    where = "on the same machine" if host in ("localhost", "127.0.0.1") else "across the internet"
    lines = [f"Run on {platform.system()}, with Postgres {where}.", "", "| Measure | Value |", "|---|---|"]
    lines += [f"| {key} | {value} |" for key, value in measured.items()]
    lines += ["", "**PASSED:** nothing happened twice and nothing was left unfinished." if not failures
              else "**FAILED:** " + "; ".join(failures[:10])]
    report = "\n".join(lines)
    print(report)
    if options.report:
        Path(options.report).write_text(report + "\n", encoding="utf-8")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
