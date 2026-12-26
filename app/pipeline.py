"""Handle one incoming message, from first sight to stored reply.

What makes this safe to repeat and to interrupt:

* The event is claimed first (unique per brand and event_id), so two deliveries
  of it cannot both act.
* No transaction is open while the model thinks.
* The change to the data, the audit record and the stored reply are committed
  together. After a crash, either all of it happened or none of it did.
"""

import contextlib
import logging
import time
from dataclasses import replace

from app import llm, replies
from app.decisions import Decision, decide, handover, order_for_photo, with_photo
from app.photos import MAX_PHOTOS_PER_ORDER, PhotoCheck, Received
from app.policies import Policy, PolicyRules, today_in_dhaka
from app.reply_check import problem_with
from app.schemas import Event
from app.scope import CustomerScope, CustomerSession, customer_session
from app.understanding import (
    CHANGING_INTENTS, KeywordRules, Understander, Understanding, about_the_shop, guess_language,
)
from app.voice import TOO_LONG, Spoken, Transcription

LEASE_SECONDS = 30  # after this, a delivery may take over an unfinished event
MEDIA_LEASE_SECONDS = 60  # longer: a recording or a photo takes extra requests
WAIT_SECONDS = 10  # how long a duplicate waits for the first delivery to finish
# Every message can cost a paid model request, so one number gets only so many.
# Changing the number gets round this: numbers with no orders also share a budget
# (llm.no_orders_budget_spent), and only WEBHOOK_SECRET stops invented senders.
MAX_MESSAGES_PER_10_MINUTES = 20
MAX_MESSAGES_PER_DAY = 100
MAX_FILES_PER_10_MINUTES = 10  # voice and photo messages cost more than typed ones
# After this many messages in an hour that were not about the shop, a number's
# messages are read by a model only if they mention something about it.
OFF_TOPIC_ALLOWED = 3

log = logging.getLogger(__name__)


def handle_event(
    event: Event, understander: Understander, transcriber: Transcription, photo_check: PhotoCheck
) -> tuple[int, dict]:
    """Return the HTTP status and body."""
    scope = CustomerScope.from_envelope(event.tenant, event.sender)
    if scope is None:
        return 422, {"detail": "`from` is not a Bangladeshi mobile number"}

    has_file = bool(event.audio or event.image)
    lease = MEDIA_LEASE_SECONDS if has_file else LEASE_SECONDS
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        with customer_session(scope) as session:
            if session.event_state(event.event_id) is None:  # looks new
                session.lock_conversation()  # so that messages sent at once are counted one by one
                # Looked at again: another delivery of it may have arrived meanwhile.
                refused = session.event_state(event.event_id) is None and _too_many(session, has_file)
                if refused:
                    log.warning("too many messages from one sender of %s", scope.tenant)
                    return 429, {"detail": refused}
            claimed = session.claim_event(event, lease)
            stored = None if claimed else session.event_state(event.event_id)
            if stored and stored[0] == "done":
                session.audit(event.event_id, "none", "duplicate", {}, stored[1]["policy_version"])
        if claimed:
            break
        if stored is None:
            # The id exists, but not for this sender. Show nothing about it.
            return 409, {"detail": "this event_id was already used by another sender"}
        state, response = stored
        if state == "done":
            return 200, {**response, "duplicate": True}
        if time.monotonic() >= deadline:
            return 202, {"event_id": event.event_id, "detail": "still being processed"}
        time.sleep(0.2)

    try:
        return 200, _process(scope, event, understander, transcriber, photo_check)
    except Exception:
        # Let a redelivery retry at once instead of waiting for the lease.
        with contextlib.suppress(Exception), customer_session(scope) as session:
            session.release_event(event.event_id)
        raise


def _too_many(session: CustomerSession, has_file: bool) -> str | None:
    """Why this number may not send another message now, or None."""
    recent, files, today = session.sent_lately()
    if has_file and files >= MAX_FILES_PER_10_MINUTES:
        return "Too many voice or photo messages from this number. Please type, or try again later."
    if recent >= MAX_MESSAGES_PER_10_MINUTES or today >= MAX_MESSAGES_PER_DAY:
        return "Too many messages from this number. Please try again later."
    return None


def _process(
    scope: CustomerScope, event: Event, understander: Understander, transcriber: Transcription,
    photo_check: PhotoCheck,
) -> dict:
    with customer_session(scope) as session:
        orders = session.orders()
        policy = session.policy(today_in_dhaka())
        refunds, photo_counts, last_language = {}, {}, None  # only a photo needs these
        if event.image:
            refunds, photo_counts = session.refunds(), session.photo_counts()
            last_language = session.last_language()
        keeps_chatting = session.off_topic_lately() >= OFF_TOPIC_ALLOWED

    if not orders and llm.no_orders_budget_spent():
        # Keyword rules only, and nothing is transcribed. Customers are not affected.
        log.warning("numbers with no orders have used their part of the model budget")
        understander, transcriber = KeywordRules(), Transcription([])

    # Outside any transaction: a slow model must not hold locks or connections.
    spoken = transcriber.listen(event.audio) if event.audio else None
    message = spoken.words if spoken else event.text
    if message:
        if (not orders or keeps_chatting) and not about_the_shop(message):
            # Nothing here about the shop, from someone we can do nothing else
            # for or who keeps chatting: not worth a paid request.
            understanding = Understanding(intent="off_topic", language=guess_language(message))
            source = "not_read"
        else:
            understanding, source = _understand(understander, message, orders, policy.text if policy else "")
        if spoken and understanding.language == "banglish":
            # Banglish is a way of typing. Someone who spoke Bangla is answered in Bangla.
            understanding = understanding.model_copy(update={"language": "bn"})
    elif spoken:
        # A voice message nobody wrote down. There is nothing to read.
        intent = "unclear" if spoken.refused == TOO_LONG else "handover"
        understanding, source = Understanding(intent=intent, language="bn"), "nobody"
    else:
        # A photo with no words.
        understanding = Understanding(intent="unclear", language=last_language or "bn")
        source = "nobody"

    photo = None
    if event.image:
        # The order the words are about, or else the one the photo is most likely for.
        rules = policy.rules if policy else PolicyRules()
        asked = decide(understanding, message, orders, rules, refunds) if message else None
        number = (asked and asked.order_id) or order_for_photo(message, orders, refunds)
        order = next((o for o in orders if o.order_id == number), None)
        photo = photo_check.receive(event.image, order, photo_counts.get(number, 0))
    # We do not know the language of a recording nobody could hear, or of a first
    # message that is only a photo: the reply is then in Bangla and in English.
    also_english = not message and (spoken is not None or last_language is None)

    # Recorded on their own, so the cost is kept even if what follows fails.
    calls = [*(transcriber.calls if spoken else []), *(getattr(understander, "calls", None) or []),
             *(photo_check.calls if photo else [])]
    if calls:
        with customer_session(scope) as session:
            session.add_model_calls(event.event_id, calls)

    with customer_session(scope) as session:
        state, response = session.event_state(event.event_id, lock=True)
        if state == "done":
            # Another delivery finished it while this one was thinking.
            return {**response, "duplicate": True}
        return _act(session, event, message, spoken, understanding, source, policy, photo, also_english)


def _understand(
    understander: Understander, message: str, orders: list, policy_text: str
) -> tuple[Understanding, str]:
    try:
        return understander.understand(message, orders, policy_text), understander.name
    except Exception as error:
        # The type only: an error message could quote the customer.
        log.warning("%s failed (%s); using keyword rules", understander.name, type(error).__name__)
        rules = KeywordRules()
        return rules.understand(message, orders, policy_text), rules.name


def _act(
    session: CustomerSession, event: Event, message: str, spoken: Spoken | None,
    understanding: Understanding, source: str, policy: Policy | None,
    photo: Received | None, also_english: bool,
) -> dict:
    """Decide, change the data and store the reply, all in the caller's transaction."""
    rules = policy.rules if policy else PolicyRules()
    version = policy.version if policy else None
    last_seq = session.lock_conversation()
    orders = session.orders()  # read again: nothing else can change them now

    if spoken and spoken.refused == TOO_LONG:
        decision = Decision("voice_too_long")  # the customer can send a shorter one: no person needed
    elif spoken and not message:
        why = f" ({spoken.refused})" if spoken.refused else ""
        decision = handover(f"a voice message could not be written down{why}", "voice_unheard")
    elif understanding.intent in CHANGING_INTENTS and event.seq <= last_seq:
        decision = Decision("superseded", understanding.intent, "superseded")
    else:
        decision = decide(understanding, message, orders, rules, session.refunds(), spoken is not None)
    if source == KeywordRules.name and decision.outcome == "handover":
        # The rules hand over because they cannot read the message, not because anyone asked.
        decision = handover("no model was available to read the message", "handover")

    # A policy answer (alone, or after an order's status) is model-written text.
    answer, blocked = "", None
    if decision.outcome in ("answer", "order_status") and understanding.policy_answer:
        blocked = problem_with(understanding.policy_answer, orders, policy.text if policy else "", rules)
        if not blocked:
            answer = understanding.policy_answer
        elif decision.outcome == "answer":
            decision = handover(f"policy answer blocked: it {blocked}", "handover")
        # After an order's status, the extra sentence is only left out: the status
        # comes from our own data, so no person is needed to give it.

    if photo:
        # Counted again now that this customer's other messages are waiting:
        # photos sent at the same moment would each have seen room for one more.
        if photo.jpeg and session.photo_counts().get(photo.order_id, 0) >= MAX_PHOTOS_PER_ORDER:
            photo = replace(photo, jpeg=None, problem="photo_limit")
        decision = with_photo(
            decision, understanding.intent, photo.order_id, photo.problem, orders, session.refunds()
        )

    refund_id = _apply(session, decision, event.event_id, version)
    if photo and photo.jpeg:
        session.add_photo(
            photo.order_id, event.event_id, photo.jpeg, photo.sha256,
            photo.verdict.model_dump() if photo.verdict else None, photo.checked_by,
        )

    order, refund_state = None, None
    if decision.order_id:
        order = session.order(decision.order_id)  # as it is after the change
        refund_state = session.refunds().get(decision.order_id)

    reply = replies.render(decision, understanding.language, order, refund_state, answer)
    if also_english:
        reply = f"{reply} {replies.render(decision, 'en', order, refund_state)}"
    elif spoken:
        # Shown back, so that a word heard wrong does not go unnoticed.
        reply = f"{replies.heard(spoken.words, understanding.language)} {reply}"
    response = {
        "event_id": event.event_id,
        "reply": reply,
        "language": understanding.language,
        "intent": understanding.intent,
        "action": {"type": decision.action, "status": decision.status, "order_id": decision.order_id},
        "duplicate": False,
        "policy_version": version,
    }
    inputs = {
        "seq": event.seq,
        "understood_by": source,
        "intent": understanding.intent,
        "claim": understanding.claim,
        "model_order_id": understanding.order_id,
        "outcome": decision.outcome,
        "handover_reason": decision.handover_reason,
        "refund_reason": decision.refund.reason if decision.refund else None,
    }
    if blocked:
        inputs["answer_blocked"] = blocked
    if spoken:
        # The audit log cannot be changed afterwards: what was heard is kept here.
        inputs |= {"heard": spoken.words, "heard_by": spoken.heard_by, "recording": spoken.recording}
        if spoken.refused:
            inputs["not_transcribed"] = spoken.refused
    if photo:
        inputs |= {"photo": photo.record, "photo_order": photo.order_id, "photo_check": photo.summary()}
    session.audit(event.event_id, decision.action, decision.status, inputs, version, refund_id)
    session.finish_event(event.event_id, response)
    session.record_seq(event.seq)
    return response


def _apply(
    session: CustomerSession, decision: Decision, event_id: str, version: int | None
) -> int | None:
    """Make the decision's changes. Returns the number of a refund it created."""
    refund_id = None
    # Cancel before refund: an automatic refund is only allowed on an order we cancelled.
    if decision.cancel_order:
        session.cancel_order(decision.order_id, event_id)
    if decision.new_address:
        session.set_address(decision.order_id, decision.new_address)
    if refund := decision.refund:
        refund_id = session.add_refund(
            decision.order_id, refund.amount_bdt, refund.state, refund.reason, version, event_id,
            refund.needs_photo,
        )
    if decision.handover_reason:
        session.add_handover(event_id, decision.handover_reason)
    return refund_id
