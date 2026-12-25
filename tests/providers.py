"""Stand-ins for the outside services, for the tests.

`ScriptedProvider` (payments) and `ScriptedModels` (the two language models)
fail exactly as a test tells them to. `running_mock` starts the client's real
payment mock, unchanged, which fails at random.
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


class ScriptedModels:
    """Answers in the shapes of the model and speech APIs, over real HTTP.

    Each request takes the next word from that model's script (and "ok" when it
    is empty): ok, 429, 500, 503, hang (answers after `delay` seconds), junk (not
    JSON), shape (JSON we did not ask for), cut (stopped early) or blocked.
    Gemini's script covers its listening requests too. A request with a picture
    is answered with `seen`.
    """

    def __init__(self):
        self.glm: list[str] = []
        self.gemini: list[str] = []
        self.elevenlabs: list[str] = []
        self.answer: dict = {"intent": "order_lookup", "language": "en"}
        self.heard = "where is ORD-1005?"  # what either transcriber writes down
        self.seen = {"shows_item": "yes", "damage": "visible", "seen": "A torn saree."}
        self.seconds = 36.0  # how long any recording is, as countTokens reports it
        self.count: list[str] = []  # the script for countTokens: ok, 500 or 503
        self.requests: list[tuple[str, dict, dict]] = []  # (model, headers, body)
        self.delay = 1.0
        self.latency = 0.0  # every answer takes this long, as a real model's would
        models = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                sent = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path.endswith(":countTokens"):  # free, so not in `requests`
                    step = models.count.pop(0) if models.count else "ok"
                    if step != "ok":
                        return self.reply(int(step), {"error": {"code": int(step)}})
                    return self.reply(200, {"totalTokens": int(models.seconds * 32)})
                if self.path == "/speech-to-text":  # a form with a file, not JSON
                    name, script, body = "elevenlabs", models.elevenlabs, sent
                elif self.path == "/chat/completions":
                    name, script, body = "glm", models.glm, json.loads(sent)
                elif self.path.endswith(":generateContent"):
                    name, script, body = "gemini", models.gemini, json.loads(sent)
                else:
                    return self.reply(404, {})
                models.requests.append((name, dict(self.headers), body))
                step = script.pop(0) if script else "ok"
                if step == "hang":
                    time.sleep(models.delay)
                if step in ("429", "500", "503"):
                    code = "1113" if name == "glm" else int(step)
                    return self.reply(int(step), {"error": {"code": code, "message": "secret detail"}})
                time.sleep(models.latency)
                if name == "elevenlabs":
                    heard = "" if step == "silent" else models.heard
                    return self.reply(200, {"text": heard, "language_code": "ben", "audio_duration_secs": 36.0})
                inline = body["contents"][0]["parts"][0].get("inlineData") if name == "gemini" else None
                if inline and inline["mimeType"].startswith("audio/"):
                    heard = "" if step == "silent" else models.heard
                    text = "noise" if step == "junk" else json.dumps({"transcript": heard}, ensure_ascii=False)
                    return self.reply(200, models.gemini_body(text, step))
                if name == "glm":  # a picture comes as a list of blocks
                    picture = isinstance(body["messages"][1]["content"], list)
                else:
                    picture = "inlineData" in body["contents"][0]["parts"][0]
                answer = models.seen if picture else models.answer
                if callable(answer):  # decide from the customer's message
                    request = body["messages"][1]["content"] if name == "glm" else body["contents"][0]["parts"][0]["text"]
                    answer = answer(json.loads(request)["message"])
                text = {"junk": "Sure! Here you go.", "shape": '{"intent": "dance"}'}.get(
                    step, json.dumps(answer, ensure_ascii=False))
                self.reply(200, models.glm_body(text, step) if name == "glm" else models.gemini_body(text, step))

            def reply(self, code, body):
                data = json.dumps(body).encode()
                try:
                    self.send_response(code)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionError):
                    pass  # the caller gave up waiting

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @staticmethod
    def glm_body(text: str, step: str) -> dict:
        finish = {"cut": "length", "blocked": "sensitive"}.get(step, "stop")
        return {
            "choices": [{"finish_reason": finish, "message": {"content": text}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100,
                      "prompt_tokens_details": {"cached_tokens": 200}},
        }

    @staticmethod
    def gemini_body(text: str, step: str) -> dict:
        usage = {"promptTokenCount": 1000, "candidatesTokenCount": 60, "thoughtsTokenCount": 40}
        if step == "blocked":
            return {"promptFeedback": {"blockReason": "SAFETY"}, "usageMetadata": usage}
        finish = "MAX_TOKENS" if step == "cut" else "STOP"
        candidate = {"finishReason": finish, "content": {"parts": [{"text": text}]}}
        return {"candidates": [candidate], "usageMetadata": usage}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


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
