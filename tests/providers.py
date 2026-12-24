"""Payment providers for the tests.

`ScriptedProvider` fails exactly as a test tells it to. `running_mock` starts the
client's real mock, unchanged, which fails at random.
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx2

MOCK = Path(__file__).resolve().parents[1] / "assignment" / "fde-data-pack" / "mock_payments.py"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def running_mock() -> Iterator[str]:
    """The real mock in its own process. Yields its URL."""
    port = free_port()
    process = subprocess.Popen(
        [sys.executable, str(MOCK)],
        env={**os.environ, "PORT": str(port)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                httpx2.get(f"{url}/refunds", timeout=1)
                break
            except httpx2.HTTPError:
                time.sleep(0.1)
        yield url
    finally:
        process.kill()
        process.wait()


class ScriptedProvider:
    """Behaves like the mock, except that the test says what each payment does.

    Each POST takes the next word from `script` (and "ok" when it is empty):
    ok, 429, 500 (nothing happens), 409, or late (the money moves, the answer
    comes after `delay` seconds).
    """

    def __init__(self):
        self.script: list[str] = []
        self.records: list[dict] = []
        self.keys: dict[str, dict] = {}
        self.posts = 0
        self.delay = 1.0
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, code, body):
                data = json.dumps(body).encode()
                try:
                    self.send_response(code)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionError):
                    pass  # the caller gave up waiting

            def do_GET(self):
                if not self.path.startswith("/refunds?"):
                    return self.reply(404, {"error": "not found"})
                query = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                found = [r for r in provider.records if all(r.get(k) == v for k, v in query.items())]
                self.reply(200, {"refunds": found})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path != "/refund":
                    return self.reply(404, {"error": "not found"})
                provider.posts += 1
                step = provider.script.pop(0) if provider.script else "ok"
                if step in ("429", "500", "409"):
                    return self.reply(int(step), {"error": step})
                key = self.headers["Idempotency-Key"]
                record = provider.keys.get(key)
                if record is None:
                    record = provider.keys[key] = provider.add(**body)
                if step == "late":
                    time.sleep(provider.delay)
                self.reply(200, record)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, tenant: str, order_id: str, amount_bdt: int) -> dict:
        record = {"tenant": tenant, "order_id": order_id, "amount_bdt": amount_bdt, "refund_id": uuid.uuid4().hex}
        self.records.append(record)
        return record

    def close(self):
        self.server.shutdown()
        self.server.server_close()
