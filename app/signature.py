"""Proof that a request to /webhook comes from the chat channel.

The webhook believes the brand and phone number written in a request, so anyone
who can reach it can write as any customer. With WEBHOOK_SECRET set, a request
must carry an HMAC-SHA256 of the exact bytes of its body, made with that secret:

    X-Hub-Signature-256: sha256=<64 hex characters>

The header and format are the ones WhatsApp webhooks use. With no secret set,
nothing is checked. A copy of a signed request sent again does nothing more,
because its event_id is already stored.
"""

import hashlib
import hmac
import json

from fastapi import HTTPException, Request

from app.config import settings

HEADER = "X-Hub-Signature-256"


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


async def from_the_channel(request: Request) -> None:
    """Refuse a request that is not signed with the secret, when one is set."""
    if not settings.webhook_secret:
        return
    sent = request.headers.get(HEADER, "")
    expected = sign(settings.webhook_secret, await request.body())
    # compare_digest takes the same time however much of a guess is right.
    if not hmac.compare_digest(sent.encode(), expected.encode()):
        raise HTTPException(401, "Missing or wrong signature.")


def as_request(event: dict) -> dict:
    """For the scripts that send messages: the body and headers of one event,
    signed if a secret is set where they run."""
    body = json.dumps(event, ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json"}
    if settings.webhook_secret:
        headers[HEADER] = sign(settings.webhook_secret, body)
    return {"content": body, "headers": headers}
