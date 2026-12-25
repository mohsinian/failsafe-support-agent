"""What the customer wants. This is the only thing a model is asked to work out.

An `Understanding` is a suggestion. It cannot do anything by itself: the code in
app/decisions.py decides what happens, from our own data and the brand's rules.
"""

import re
from typing import Literal, Protocol

from pydantic import BaseModel, Field

Intent = Literal[
    "order_lookup", "cancel", "address_change", "refund_request",
    "policy_question", "handover", "unclear", "off_topic",
]
Language = Literal["bn", "en", "banglish"]
Claim = Literal["damaged", "expired", "not_delivered", "change_of_mind", "unknown"]

# Requests that change something. Order of messages matters for these.
CHANGING_INTENTS = ("cancel", "address_change", "refund_request")


class Understanding(BaseModel):
    intent: Intent
    language: Language
    order_id: str | None = None
    new_address: str | None = Field(default=None, max_length=300)
    claim: Claim = "unknown"
    policy_answer: str | None = Field(default=None, max_length=600)


class Understander(Protocol):
    """A model adapter, the keyword rules, or a scripted fake in tests."""

    name: str

    def understand(self, message: str, orders: list, policy_text: str) -> Understanding: ...


BANGLA = re.compile(r"[ঀ-৿]")
BANGLISH_WORDS = {
    "amar", "apnar", "ami", "kobe", "koto", "din", "chai", "korbo", "korte", "taka",
    "ferot", "ache", "ki", "kothay", "hobe", "bhai", "er", "ta", "te",
}
# Anything that asks for a change, or reports a problem, goes to a person when no
# model is available.
CHANGE_WORDS = (
    "cancel", "refund", "return", "address", "change", "money back", "batil", "ferot",
    "thikana", "বাতিল", "ফেরত", "ঠিকানা", "পরিবর্তন", "রিফান্ড", "ক্যান্সেল",
    "damage", "broken", "torn", "expired", "wrong", "noshto", "chhera", "bhanga",
    "নষ্ট", "ছেঁড়া", "ভাঙা",
)
PERSON_WORDS = ("human", "agent", "person", "manager", "manush", "মানুষ", "প্রতিনিধি")
LOOKUP_WORDS = (
    "status", "where", "when", "track", "kobe", "kothay", "কবে", "কোথায়", "অবস্থা", "স্ট্যাটাস", "ord-",
)

# Words that show a message may be about the shop. They decide only whether a
# message from a number with no orders, or from one that keeps chatting about
# other things, is worth a paid model request. In Latin letters a word must
# begin with one ("orders" counts, "border" does not).
SHOP_WORDS = re.compile(
    r"\b(?:ord|order|cancel|refund|return|replace|exchange|deliver|parcel|courier|address|warranty|"
    r"guarantee|pay|paid|price|money|charge|product|item|stock|size|shop|store|buy|sell|policy|damage|"
    r"broken|torn|expired|wrong|missing|human|agent|person|manager|complain|"
    r"batil|ferot|thikana|taka|dam\b|jinish|dokan|kinte|pathan|manush|noshto|chhera|bhanga)",
    re.IGNORECASE,
)
SHOP_WORDS_BANGLA = (
    "অর্ডার", "বাতিল", "ক্যান্সেল", "ফেরত", "রিফান্ড", "রিটার্ন", "বদল", "ডেলিভারি", "পার্সেল", "কুরিয়ার",
    "ঠিকানা", "ওয়ারেন্টি", "গ্যারান্টি", "পেমেন্ট", "টাকা", "দাম", "পণ্য", "দোকান", "কিনতে", "পাঠা", "নষ্ট",
    "ছেঁড়া", "ভাঙা", "মেয়াদ", "ভুল", "মানুষ", "প্রতিনিধি", "অভিযোগ",
)


def about_the_shop(message: str) -> bool:
    return bool(SHOP_WORDS.search(message)) or any(word in message for word in SHOP_WORDS_BANGLA)


def guess_language(message: str) -> Language:
    if BANGLA.search(message):
        return "bn"
    words = set(re.findall(r"[a-z]+", message.lower()))
    return "banglish" if words & BANGLISH_WORDS else "en"


class KeywordRules:
    """The last resort, used without a model. It can only look up or hand over."""

    name = "keyword_rules"

    def understand(self, message: str, orders: list, policy_text: str) -> Understanding:
        text = message.lower()
        asks_for_more = any(word in text for word in CHANGE_WORDS + PERSON_WORDS)
        lookup = not asks_for_more and any(word in text for word in LOOKUP_WORDS)
        return Understanding(
            intent="order_lookup" if lookup else "handover", language=guess_language(message)
        )
