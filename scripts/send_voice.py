"""Send a recording to a running app as a customer's voice message.

    python scripts/send_voice.py note.ogg
    python scripts/send_voice.py note.m4a --url https://example.com --tenant bytekart --from +8801700000000

With --listen it sends nothing to the app: it asks each transcriber that has a
key in .env what it hears, with the time and the cost, to compare them.

    python scripts/send_voice.py --listen first.ogg second.m4a
"""

import argparse
import base64
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.signature import as_request  # noqa: E402

SECRET = os.environ.get("WEBHOOK_SECRET", "")  # signs what is sent, if set

TYPES = {
    ".ogg": "audio/ogg", ".opus": "audio/opus", ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
    ".mp4": "audio/mp4", ".aac": "audio/aac", ".wav": "audio/wav", ".webm": "audio/webm",
    ".flac": "audio/flac",
}


def listen(paths: list[Path]) -> None:
    from app import voice

    ears = voice.configured()
    if not ears:
        sys.exit("Set GEMINI_API_KEY or ELEVENLABS_API_KEY in .env first.")
    for path in paths:
        print(path.name)
        for ear in ears:
            words, call = ear.hear(path.read_bytes(), TYPES[path.suffix.lower()])
            print(f"    {call.model}: {call.result}, {call.latency_ms} ms, USD {call.cost_usd:.6f}")
            print(f"        {words}")


def send(path: Path, url: str, tenant: str, sender: str, seq: int) -> None:
    event = {
        "event_id": f"voice-{uuid.uuid4().hex[:8]}", "tenant": tenant, "from": sender, "seq": seq,
        "sent_at": datetime.now(timezone.utc).isoformat(),
        "audio": {"mime_type": TYPES[path.suffix.lower()],
                  "data": base64.b64encode(path.read_bytes()).decode()},
    }
    reply = httpx2.post(f"{url.rstrip('/')}/webhook", **as_request(event, SECRET), timeout=90)
    if reply.status_code != 200:
        sys.exit(f"HTTP {reply.status_code}: {reply.text[:300]}")
    body = reply.json()
    print(f"{event['event_id']} [{body['action']['type']}, {body['action']['status']}] {body['reply']}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--listen", action="store_true", help="only print what each transcriber hears")
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--tenant", default="aurora")
    parser.add_argument("--from", dest="sender", default="+8801711000001")
    parser.add_argument("--seq", type=int, default=100, help="higher than this customer's last message")
    args = parser.parse_args()

    sys.stdout.reconfigure(encoding="utf-8")
    if unknown := [path.name for path in args.files if path.suffix.lower() not in TYPES]:
        sys.exit(f"Unknown kind of recording: {', '.join(unknown)}")
    if args.listen:
        listen(args.files)
    else:
        for path in args.files:
            send(path, args.url, args.tenant, args.sender, args.seq)


if __name__ == "__main__":
    main()
