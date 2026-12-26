"""Send a photo to a running app as a customer's message.

    python scripts/send_photo.py torn.jpg
    python scripts/send_photo.py torn.jpg --text "ORD-2001 arrived torn, I want my money back"

With --check it sends nothing to the app: it asks each vision model that has a
key in .env what it sees, with the time and the cost, to compare them.

    python scripts/send_photo.py --check torn.jpg --item "Jamdani saree"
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

TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def check(paths: list[Path], item: str) -> None:
    import json

    from app import llm, photos

    models = photos.configured()
    if not models:
        sys.exit("Set ZAI_API_KEY or GEMINI_API_KEY in .env first.")
    for path in paths:
        print(path.name)
        jpeg = photos.as_jpeg(path.read_bytes())
        if jpeg is None:
            print("    not a picture we accept")
            continue
        question = json.dumps({"ordered_item": item, "quantity": 1})
        picture = base64.b64encode(jpeg).decode()
        for model in models:
            verdict, call = llm.ask(model, photos.PROMPT, question, read=photos.read_verdict, picture=picture)
            print(f"    {call.model}: {call.result}, {call.latency_ms} ms, USD {call.cost_usd:.6f}")
            if verdict:
                print(f"        {verdict.summary()}")


def send(path: Path, url: str, tenant: str, sender: str, seq: int, text: str) -> None:
    event = {
        "event_id": f"photo-{uuid.uuid4().hex[:8]}", "tenant": tenant, "from": sender, "seq": seq,
        "sent_at": datetime.now(timezone.utc).isoformat(), "text": text,
        "image": {"mime_type": TYPES[path.suffix.lower()],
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
    parser.add_argument("--check", action="store_true", help="only print what each model sees")
    parser.add_argument("--item", default="Jamdani saree", help="with --check: the item that was ordered")
    parser.add_argument("--text", default="", help="words sent with the photo")
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--tenant", default="aurora")
    parser.add_argument("--from", dest="sender", default="+8801711000001")
    parser.add_argument("--seq", type=int, default=100, help="higher than this customer's last message")
    args = parser.parse_args()

    sys.stdout.reconfigure(encoding="utf-8")
    if unknown := [path.name for path in args.files if path.suffix.lower() not in TYPES]:
        sys.exit(f"Not a JPEG, PNG or WebP file: {', '.join(unknown)}")
    if args.check:
        check(args.files, args.item)
    else:
        for path in args.files:
            send(path, args.url, args.tenant, args.sender, args.seq, args.text)


if __name__ == "__main__":
    main()
