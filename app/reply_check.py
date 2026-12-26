"""Check text the model wrote before a customer sees it.

Policy answers are the only model-written text. A wrong one cannot change
anything, but it could mislead, so anything that cannot be traced to the policy
or to this customer's own orders is not sent.
"""

import re
import unicodedata

from app.decisions import BANGLA_DIGITS, order_numbers_in
from app.policies import PolicyRules
from app.scope import StoredOrder

NUMBER = re.compile(r"[0-9]+")
PHONE = re.compile(r"(?:[0-9][\s-]?){10,}")
LINK = re.compile(r"https?://|www\.", re.IGNORECASE)
# Claims that something was done. A policy may say what happens ("damaged items
# are refunded"), but a model's answer must not say that it has happened to this
# customer. It is a list of wordings, so it catches the usual ones, not all.
NOT_AFTER_IF = "".join(rf"(?<!\b{word} )" for word in ("if", "when", "once", "after", "until", "unless", "before"))
# "your refund", but not "once your refund ...": that says nothing has happened.
YOURS = NOT_AFTER_IF + r"\b(?:your|the (?:refund|money))\b[^.!?]{0,40}?"
CLAIMS = (
    r"\b(?:has|have) been (?:refunded|cancelled|canceled|approved|changed)\b",
    # "Your refund is approved", "your order was cancelled"
    YOURS + r"\b(?:is|are|was|were|got)(?: now| already| successfully)? "
    r"(?:refunded|cancell?ed|approved|changed|updated)\b",
    # "Your money has been sent", "your refund is being processed"
    YOURS + r"\b(?:has been|have been|was|were|is being)(?: \w+)? (?:processed|sent|paid|issued)\b",
    # "We refunded your money", "I've already cancelled it"
    r"\b(?:I|we)(?:['’]ve| have| just| already)* "
    r"(?:refunded|cancell?ed|approved|changed|updated|processed|sent|paid)\b",
    # "Refund done", "your refund is on its way"
    r"\brefund (?:is )?(?:done|complete|completed|successful|on (?:its|the) way)\b"
    r"|\brefund (?:approved|issued|sent)\b",
    # Bangla: cancelled, approved, changed or paid back; "I have done it"
    r"(?:রিফান্ড|বাতিল|অনুমোদন|অনুমোদিত|পরিবর্তন|ফেরত)[^।.!?]{0,12}?(?:হয়েছে|হয়ে গেছে|দিয়েছি|করেছি)",
    r"টাকা[^।.!?]{0,20}?(?:পাঠানো হয়েছে|পাঠিয়ে দিয়েছি|পাঠিয়েছি)|করে দিয়েছি|করা হয়ে গেছে",
    # Banglish
    r"\b(?:cancel|refund|approve|change)\w*(?: kora)? (?:hoyeche|hoyese|hoise|diyechi|korechi|dilam)\b",
    r"\btaka\b[^.!?]{0,20}?(?:pathano hoyeche|pathiye diyechi|pathaisi)|kore diyechi|hoye geche",
)


def _one_form(text: str) -> str:
    # A Bangla letter such as য় can be stored as one code point or two.
    return unicodedata.normalize("NFC", text)


CLAIMS_ACTION = re.compile(_one_form("|".join(CLAIMS)), re.IGNORECASE)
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
    if CLAIMS_ACTION.search(_one_form(answer)):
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
