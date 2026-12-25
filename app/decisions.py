"""What to do about a request. Pure functions: no database and no model.

Everything here follows from the order in our database and the brand's rules.
The message only says what kind of thing the customer wants. The tables these
functions implement are in the plan, sections 5.3 and 5.4.
"""

import re
import unicodedata
from dataclasses import dataclass, replace

from app.policies import PolicyRules
from app.scope import StoredOrder
from app.understanding import CHANGING_INTENTS, Understanding

AUTO_REFUND_LIMIT_BDT = 2000
BEFORE_DELIVERY = ("placed", "packed", "shipped")
ORDER_NUMBER = re.compile(r"ORD[-\s]?([0-9]+)", re.IGNORECASE)
BANGLA_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
REFUND_STATUS = {  # refund state -> action.status
    "pending_approval": "pending_approval",
    "approved": "queued",
    "sending": "queued",
    "succeeded": "done",
    "rejected": "refused",
    "needs_review": "pending_approval",
}


@dataclass(frozen=True)
class NewRefund:
    amount_bdt: int
    state: str  # "pending_approval" or "approved"
    reason: str  # shown to the approver
    needs_photo: bool = False  # the policy asks for one before this is approved


@dataclass(frozen=True)
class Decision:
    outcome: str  # which reply sentence to send
    action: str = "none"  # action.type in the response
    status: str = "done"  # action.status in the response
    order_id: str | None = None
    also: tuple[str, ...] = ()  # extra reply sentences
    handover_reason: str | None = None  # set: a person must look at this
    cancel_order: bool = False
    new_address: str | None = None
    refund: NewRefund | None = None
    listed: tuple[str, ...] = ()  # the customer's order numbers, when asking which


def order_numbers_in(message: str) -> list[str]:
    """The order numbers written in the message, without repeats."""
    found = ORDER_NUMBER.findall(message.translate(BANGLA_DIGITS))
    return list(dict.fromkeys(f"ORD-{digits}" for digits in found))


def handover(reason: str, outcome: str = "handover_check", order_id: str | None = None) -> Decision:
    return Decision(outcome, "handover", "queued", order_id, handover_reason=reason)


def pick_order(
    understanding: Understanding, message: str, orders: list[StoredOrder]
) -> StoredOrder | Decision:
    """The order this request is about, or the reply to send instead.

    For a change, the model does not get to choose: it must be the number the
    customer wrote, or their only order.
    """
    changing = understanding.intent in CHANGING_INTENTS
    own = {order.order_id: order for order in orders}
    suggested = (understanding.order_id or "").upper() or None
    written = order_numbers_in(message)

    not_found = Decision("not_found", understanding.intent, "refused")
    if suggested and suggested not in own:
        return not_found
    if len(written) == 1 and written[0] not in own:
        return not_found
    if not orders:
        return Decision("no_orders")
    ask = Decision("which_order", listed=tuple(own))
    if len(written) > 1:
        return ask
    if written:
        return own[written[0]]
    if len(orders) == 1:
        return orders[0]
    if suggested and not changing:
        return own[suggested]
    return ask


def order_for_photo(caption: str, orders: list[StoredOrder], refunds: dict[str, str]) -> str | None:
    """Which order a photo is evidence for, when the words with it do not settle it.

    The number written, else the only refund waiting for a decision, else the only order.
    """
    own = [order.order_id for order in orders]
    if written := order_numbers_in(caption):
        return written[0] if len(written) == 1 and written[0] in own else None
    waiting = [number for number in own if refunds.get(number) == "pending_approval"]
    if len(waiting) == 1:
        return waiting[0]
    return own[0] if len(own) == 1 else None


def with_photo(
    decision: Decision, intent: str, order_id: str | None, problem: str | None,
    orders: list[StoredOrder], refunds: dict[str, str],
) -> Decision:
    """The reply to a message that has a photo.

    `decision` is what the words asked for, `order_id` the order the photo is for,
    and `problem` why the photo is not kept (see app/photos.py).
    """
    own = tuple(order.order_id for order in orders)
    # No words, or words that only go with the photo ("it is torn, look").
    only_a_photo = decision.outcome in ("unclear", "off_topic") or (
        decision.outcome == "which_order" and intent == "refund_request"
    )
    if only_a_photo:
        if problem == "photo_unreadable":
            return handover("a photo could not be opened", "photo_unreadable", order_id)
        if not orders:
            return Decision("no_orders")
        if order_id is None:
            return Decision("photo_which_order", listed=own)
        if problem:
            return Decision(problem, order_id=order_id)
        if refunds.get(order_id) == "pending_approval":
            return Decision("photo_got", "refund_request", "pending_approval", order_id,
                            also=("photo_person_looks",))
        return Decision("photo_got", "handover", "queued", order_id, also=("handover",),
                        handover_reason="a photo arrived with no refund waiting for it")

    # The request is answered as usual, with a sentence about the photo.
    if decision.outcome in ("not_found", "no_orders"):
        return decision
    also = tuple(sentence for sentence in decision.also if sentence != "send_photo")
    if problem is None and order_id is None:
        return replace(decision, also=(*also, "photo_which_order"), listed=own)
    reason = decision.handover_reason
    if problem == "photo_unreadable":
        reason = reason or "a photo could not be opened"
    return replace(decision, also=(*also, problem or "photo_got"),
                   order_id=decision.order_id or order_id, handover_reason=reason)


def decide_lookup(order: StoredOrder) -> Decision:
    if order.status is None:
        return handover("order status is unknown", order_id=order.order_id)
    return Decision("order_status", "order_lookup", "done", order.order_id)


def decide_cancel(order: StoredOrder, rules: PolicyRules, refund_state: str | None) -> Decision:
    number = order.order_id
    if order.status == "cancelled":
        return Decision("already_cancelled", "cancel", "refused", number)
    if order.status is None or order.payment is None:
        return handover("order status or payment method is unknown", order_id=number)

    rule = rules.cancel.cod if order.payment == "COD" else rules.cancel.prepaid
    if rule and order.status in rule.refuse:
        also = ()
        if rules.suggest_return_after_shipping:
            also = ("refuse_or_return",) if order.status == "shipped" else ("ask_return",)
        return Decision("cancel_refused", "cancel", "refused", number, also=also)
    if not rule or order.status not in rule.allow:
        return handover("the policy does not cover cancelling this order", order_id=number)

    cancelled = Decision("cancelled", "cancel", "done", number, cancel_order=True)
    if order.payment == "COD":
        return cancelled
    # A prepaid order that we cancel is owed its money back, under the refund rules.
    after = replace(order, status="cancelled", cancelled_by_event="this message")
    refund = decide_refund(after, rules, "unknown", refund_state)
    if refund.refund:
        sentence = "refund_processing" if refund.refund.state == "approved" else "refund_waiting"
        return replace(cancelled, also=(sentence,), refund=refund.refund)
    if refund.handover_reason:
        return replace(cancelled, also=("refund_checked_by_person",), handover_reason=refund.handover_reason)
    return cancelled


def decide_address(order: StoredOrder, rules: PolicyRules, new_address: str | None) -> Decision:
    number = order.order_id
    if order.status == "cancelled":
        if order.cancelled_by_event:
            # They cancelled it with us and now seem to want it: a person decides.
            return handover("address change for an order the customer cancelled", order_id=number)
        return Decision("already_cancelled", "address_change", "refused", number)
    if order.status is None:
        return handover("order status is unknown", order_id=number)

    rule = rules.address_change
    if rule and order.status in rule.refuse:
        return Decision("address_refused", "address_change", "refused", number)
    if not rule or order.status not in rule.allow:
        return handover("the policy does not cover changing the address", order_id=number)
    if not new_address:
        return Decision("address_missing", order_id=number)
    return Decision("address_changed", "address_change", "done", number, new_address=new_address)


def decide_refund(order: StoredOrder, rules: PolicyRules, claim: str, refund_state: str | None) -> Decision:
    """Section 5.4 of the plan, in the same order. The first match wins."""
    number = order.order_id
    if refund_state:
        return Decision("refund_exists", "refund_request", REFUND_STATUS[refund_state], number)
    if order.payment == "COD" and order.status not in (None, "delivered"):
        return Decision("refund_nothing_paid", "refund_request", "refused", number)
    if order.status is None or order.total_bdt is None or order.payment is None:
        return handover("status, total or payment method is unknown", order_id=number)
    if order.status == "cancelled" and not order.cancelled_by_event:
        return handover("cancelled before this service: it may already be refunded", order_id=number)
    if order.status in BEFORE_DELIVERY:
        rule = rules.cancel.prepaid
        decision = handover("refund asked for an order not yet delivered", "refund_not_delivered", number)
        return replace(decision, also=("can_cancel",)) if rule and order.status in rule.allow else decision
    if order.status == "delivered" and claim == "change_of_mind" and rules.change_of_mind_refunds:
        return Decision("refund_no_change_of_mind", "refund_request", "refused", number)

    needs_photo = claim == "damaged" and rules.damaged_items_need_photo
    also = ("send_photo",) if needs_photo else ()

    def refund(state: str, reason: str) -> Decision:
        status = "queued" if state == "approved" else "pending_approval"
        outcome = "refund_queued" if state == "approved" else "refund_pending"
        waits_for_photo = needs_photo and state == "pending_approval"
        return Decision(
            outcome, "refund_request", status, number, also=also,
            refund=NewRefund(order.total_bdt, state, reason, waits_for_photo),
        )

    if order.total_bdt > AUTO_REFUND_LIMIT_BDT:
        return refund("pending_approval", f"above BDT {AUTO_REFUND_LIMIT_BDT}" + ("; damaged item, photo needed" if needs_photo else ""))
    if "total_sign_corrected" in order.review_reasons:
        return refund("pending_approval", "the amount was corrected while cleaning the data")
    if order.payment == "COD":
        return refund("pending_approval", "cash on delivery: there is no electronic method to refund to")
    if order.status == "cancelled":
        return refund("approved", "cancelled through this service, prepaid, within the limit")
    if needs_photo:
        return refund("pending_approval", "damaged item: photo needed")
    why = "no reason given" if claim == "unknown" else claim.replace("_", " ")
    return refund("pending_approval", f"delivered order, {why}: needs inspection or the delivery date")


def quoted_address(address: str | None, message: str) -> str | None:
    """The new address, only if the customer actually wrote it in this message."""
    if not address:
        return None

    def squash(value: str) -> str:
        # The same Bangla letter can be stored as one code point or two, and a
        # model may write ৫ as 5: neither makes it a different address.
        value = unicodedata.normalize("NFC", value).translate(BANGLA_DIGITS)
        return " ".join(value.split()).casefold()

    return address.strip() if squash(address) in squash(message) else None


def decide(
    understanding: Understanding,
    message: str,
    orders: list[StoredOrder],
    rules: PolicyRules,
    refunds: dict[str, str],
    by_voice: bool = False,  # `message` is what was heard, which may be wrong
) -> Decision:
    decision = _decide(understanding, message, orders, rules, refunds)
    if by_voice and decision.new_address:
        # A wrong house number is easy to mishear and would be saved as it is.
        return handover("a new address heard in a voice message: a person confirms it",
                        order_id=decision.order_id)
    if by_voice and decision.refund:
        # Tells the approver to check what was asked.
        noted = replace(decision.refund, reason=f"{decision.refund.reason}; asked by voice")
        return replace(decision, refund=noted)
    return decision


def _decide(
    understanding: Understanding,
    message: str,
    orders: list[StoredOrder],
    rules: PolicyRules,
    refunds: dict[str, str],
) -> Decision:
    intent = understanding.intent
    if intent == "off_topic":
        return Decision("off_topic")  # nobody is asked to look at it
    if intent == "handover":
        return handover("the customer asked for a person", "handover")
    if intent == "unclear":
        return Decision("unclear")
    if intent == "policy_question":
        if understanding.policy_answer:
            return Decision("answer")
        return handover("a policy question the model could not answer")

    order = pick_order(understanding, message, orders)
    if isinstance(order, Decision):
        return order
    if intent == "order_lookup":
        return decide_lookup(order)
    state = refunds.get(order.order_id)
    if intent == "cancel":
        return decide_cancel(order, rules, state)
    if intent == "address_change":
        return decide_address(order, rules, quoted_address(understanding.new_address, message))
    return decide_refund(order, rules, understanding.claim, state)
