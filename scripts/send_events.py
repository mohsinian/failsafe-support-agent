"""Send every line of events.jsonl to a running app, and show what came back.

    python scripts/send_events.py                        (http://localhost:8000)
    python scripts/send_events.py https://example.com

A line whose event_id was already handled gets the stored reply, marked "duplicate".
"""

import json
import os
import sys
from pathlib import Path

import httpx2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.signature import as_request  # noqa: E402

SECRET = os.environ.get("WEBHOOK_SECRET", "")  # signs what is sent, if set

EVENTS = Path(__file__).resolve().parents[1] / "assignment" / "fde-data-pack" / "events.jsonl"


def main() -> None:
    url = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000").rstrip("/")
    sys.stdout.reconfigure(encoding="utf-8")
    for line in EVENTS.read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        print(f"{event['event_id']} {event['tenant']}: {event['text']}")
        reply = httpx2.post(f"{url}/webhook", **as_request(event, SECRET), timeout=60)
        if reply.status_code != 200:
            print(f"    HTTP {reply.status_code}: {reply.text}\n")
            continue
        body = reply.json()
        action = body["action"]
        again = ", duplicate" if body["duplicate"] else ""
        print(f"    [{action['type']}, {action['status']}{again}] {body['reply']}\n")


if __name__ == "__main__":
    main()
