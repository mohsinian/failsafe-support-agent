"""Talking to the client's payment provider.

The provider is unreliable: it may answer 429 or 500, or move the money and then
answer late. So a missing answer never means "nothing happened". Two rules keep
a refund from being paid twice:

1. Before every attempt, ask the provider whether this order already has a
   refund. If it does, no money is sent.
2. Every attempt for an order carries the same idempotency key, so the provider
   itself returns the first payment instead of making a second.
"""

from dataclasses import dataclass

import httpx2

from app.config import settings


@dataclass(frozen=True)
class Outcome:
    """What one attempt led to."""

    kind: str  # "paid", "retry" (try again later) or "review" (a person must look)
    why: str = ""
    refund_id: str | None = None  # the provider's, when paid


def _url(path: str) -> str:
    # A trailing slash in the setting would give "//refunds", which the provider does not know.
    return settings.payments_url.rstrip("/") + path


def pay(tenant: str, order_id: str, amount_bdt: int, key: str) -> Outcome:
    """One attempt: ask first, and send money only if the provider shows none."""
    return check(tenant, order_id, amount_bdt) or send_refund(tenant, order_id, amount_bdt, key)


def check(tenant: str, order_id: str, amount_bdt: int) -> Outcome | None:
    """None if the provider has no refund for this order. Otherwise what to do."""
    records = find_refunds(tenant, order_id)
    if records is None:
        return Outcome("retry", "could not ask the provider what it has")
    if not records:
        return None
    if len(records) == 1 and records[0].get("amount_bdt") == amount_bdt:
        return Outcome("paid", "the provider already had it", records[0].get("refund_id"))
    amounts = ", ".join(str(record.get("amount_bdt")) for record in records)
    return Outcome("review", f"the provider shows other refunds for this order: BDT {amounts}")


def find_refunds(tenant: str, order_id: str) -> list[dict] | None:
    """The provider's records for this order, or None if it could not say."""
    try:
        response = httpx2.get(
            _url("/refunds"),
            params={"tenant": tenant, "order_id": order_id},
            timeout=settings.payment_timeout_seconds,
        )
        response.raise_for_status()
        return list(response.json()["refunds"])
    except (httpx2.HTTPError, ValueError, KeyError, TypeError):
        return None


def send_refund(tenant: str, order_id: str, amount_bdt: int, key: str) -> Outcome:
    try:
        response = httpx2.post(
            _url("/refund"),
            json={"tenant": tenant, "order_id": order_id, "amount_bdt": amount_bdt},
            headers={"Idempotency-Key": key},
            timeout=settings.payment_timeout_seconds,
        )
    except httpx2.HTTPError as error:
        # A timeout or a dropped connection: the money may or may not have moved.
        return Outcome("retry", f"no answer ({type(error).__name__})")

    code = response.status_code
    if code == 429 or code >= 500:
        return Outcome("retry", f"the provider answered {code}")
    if code != 200:
        # 409 means this key was used for a different payment. Retrying cannot fix that.
        return Outcome("review", f"the provider answered {code}")
    try:
        record = response.json()
        refund_id, paid = record["refund_id"], record["amount_bdt"]
    except (ValueError, KeyError, TypeError):
        return Outcome("retry", "the answer could not be read")
    if paid != amount_bdt:
        return Outcome("review", f"the provider recorded BDT {paid}, not BDT {amount_bdt}")
    return Outcome("paid", "", refund_id)


def reachable() -> bool:
    try:
        httpx2.get(_url("/refunds"), params={"tenant": "-"}, timeout=3).raise_for_status()
    except httpx2.HTTPError:
        return False
    return True
