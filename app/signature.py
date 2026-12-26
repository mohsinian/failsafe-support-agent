"""Proof that a request to /webhook comes from the chat channel.

The webhook believes the brand and phone number written in a request, so anyone
who can reach it can write as any customer. With WEBHOOK_SECRET set, a request
must carry an HMAC-SHA256 of the exact bytes of its body, made with that secret:

    X-Hub-Signature-256: sha256=<64 hex characters>

The header and format are the ones WhatsApp webhooks use. With no secret set,
nothing is checked (app/main.py). A copy of a signed request sent again does
nothing more, because its event_id is already stored.

Standard library only: the scripts that send messages use this too, and they
need nothing but httpx2 installed.
"""

import hashlib
import hmac
import json

HEADER = "X-Hub-Signature-256"


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def matches(secret: str, body: bytes, sent: str) -> bool:
    # compare_digest takes the same time however much of a guess is right.
    return hmac.compare_digest(sent.encode(), sign(secret, body).encode())


def as_request(event: dict, secret: str) -> dict:
    """For the scripts that send messages: the body and headers of one event,
    signed if there is a secret."""
    body = json.dumps(event, ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json"}
    if secret:
        headers[HEADER] = sign(secret, body)
    return {"content": body, "headers": headers}
