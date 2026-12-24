"""Check text the model wrote before a customer sees it.

Policy answers are the only model-written text. A wrong one cannot change
anything, but it could mislead, so anything that cannot be traced to the policy
or to this customer's own orders is not sent.
"""

import re

from app.decisions import BANGLA_DIGITS, order_numbers_in
from app.policies import PolicyRules
from app.scope import StoredOrder

NUMBER = re.compile(r"[0-9]+")
PHONE = re.compile(r"(?:[0-9][\s-]?){10,}")
LINK = re.compile(r"https?://|www\.", re.IGNORECASE)
# "Has been refunded", "I have cancelled", and the Bangla and Banglish for "done".
CLAIMS_ACTION = re.compile(
    r"\b(has|have) been (refunded|cancelled|canceled|approved|changed)\b"
    r"|\bI( have|'ve)? (refunded|cancelled|canceled|approved|changed)\b"
    r"|করে দিয়েছি|করা হয়ে গেছে|kore diyechi|hoye geche",
    re.IGNORECASE,
)
WARRANTY = re.compile(r"warranty|guarantee|ওয়ারেন্টি|গ্যারান্টি", re.IGNORECASE)
PERIOD = re.compile(r"[0-9]|year|month|bochor|bosor|mash|বছর|মাস", re.IGNORECASE)


def _numbers(text: str) -> set[int]:
    text = text.translate(BANGLA_DIGITS).replace(",", "")
    return {int(match) for match in NUMBER.findall(text)}


def problem_with(
    answer: str, orders: list[StoredOrder], policy_text: str, rules: PolicyRules
) -> str | None:
    """Why this text must not be sent, or None if it passes."""
    plain = answer.translate(BANGLA_DIGITS)
    if PHONE.search(plain):
        return "contains a phone number"
    if LINK.search(plain) and not LINK.search(policy_text):
        return "contains a link"
    if set(order_numbers_in(plain)) - {order.order_id for order in orders}:
        return "names an order that is not this customer's"
    if CLAIMS_ACTION.search(answer):
        return "claims that something was done"
    if rules.never_state_warranty_duration and WARRANTY.search(plain) and PERIOD.search(plain):
        return "states a warranty duration"

    facts = [policy_text] + [
        f"{o.order_id} {o.item} {o.qty} {o.total_bdt} {o.order_date} {o.address}" for o in orders
    ]
    unknown = _numbers(plain) - _numbers(" ".join(facts))
    if unknown:
        return "contains a number that is not in the policy or the orders"
    return None
