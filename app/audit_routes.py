"""The audit view: what happened to one message or one refund, and who decided.

Read-only, for signed-in approvers, and only for their own brands. Everything
shown was written when it happened: the message and its reply, the model
requests, and the audit log, which the app can add to but not change.
"""

from fastapi import APIRouter, Depends, HTTPException, Request

from app import db
from app.approval_routes import PAGE_HEADERS, templates
from app.approvers import Approver, current_approver
from app.policies import DHAKA
from app.schemas import Tenant

router = APIRouter()


def message_trail(tenant: str, event_id: str, refund_id: int | None = None) -> dict | None:
    """Everything recorded about one message. None if there is nothing.

    With `refund_id`, entries about any other refund are left out.
    """
    key = (tenant, event_id)
    with db.ops_session() as conn:
        message = conn.execute(
            "SELECT tenant, event_id, seq, sent_at, received_at, state, text, response "
            "FROM events WHERE tenant = %s AND event_id = %s", key
        ).fetchone()
        entries = conn.execute(
            "SELECT at, actor, action, outcome, inputs, policy_version, refund_id FROM audit_log "
            "WHERE tenant = %s AND event_id = %s "
            "AND (refund_id IS NULL OR %s::bigint IS NULL OR refund_id = %s) ORDER BY id",
            (*key, refund_id, refund_id),
        ).fetchall()
        refunds = conn.execute(
            "SELECT id, order_id, amount_bdt, state, reason, note, attempts, decided_by, "
            "decided_at, provider_refund_id, created_at FROM refunds "
            "WHERE tenant = %s AND event_id = %s AND (%s::bigint IS NULL OR id = %s) ORDER BY id",
            (*key, refund_id, refund_id),
        ).fetchall()
        calls = conn.execute(
            "SELECT at, provider, model, result, input_tokens, output_tokens, cost_usd, latency_ms "
            "FROM llm_calls WHERE tenant = %s AND event_id = %s ORDER BY id", key
        ).fetchall()
        photo = conn.execute("SELECT id FROM photos WHERE tenant = %s AND event_id = %s", key).fetchone()
    if not (message or entries or refunds):
        return None
    if message:
        # What was heard in a voice message, or sent as a photo, is in the agent's entry.
        recorded = {name: value for entry in entries for name, value in entry["inputs"].items()}
        message["voice"] = "recording" in recorded
        message["heard"] = recorded.get("heard")
        message["sent_photo"] = "photo" in recorded
        message["photo_id"] = photo["id"] if photo else None
    return {"message": message, "refunds": refunds, "entries": entries, "model_calls": calls}


def refund_trail(refund_id: int, brands: list[str]) -> dict | None:
    """The message that asked for a refund, and everything done to it since."""
    with db.ops_session() as conn:
        refund = conn.execute(
            "SELECT tenant, event_id FROM refunds WHERE id = %s AND tenant = ANY(%s)", (refund_id, brands)
        ).fetchone()
    # Another brand's refund reads like one that does not exist.
    return message_trail(refund["tenant"], refund["event_id"], refund_id) if refund else None


@router.get("/api/audit")
def audit_of_a_message(tenant: Tenant, event_id: str, approver: Approver = Depends(current_approver)):
    trail = message_trail(tenant, event_id) if tenant in approver.brands else None
    if trail is None:
        raise HTTPException(404, "No such message")
    return trail


@router.get("/api/refunds/{refund_id}/audit")
def audit_of_a_refund(refund_id: int, approver: Approver = Depends(current_approver)):
    trail = refund_trail(refund_id, approver.brands)
    if trail is None:
        raise HTTPException(404, "No such refund")
    return trail


@router.get("/audit")
def audit_page(
    request: Request, tenant: str = "", event_id: str = "", refund_id: str = "",
    approver: Approver = Depends(current_approver),
):
    trail = None
    asked = bool(refund_id or event_id)
    if refund_id.isdecimal():
        trail = refund_trail(int(refund_id), approver.brands)
    elif event_id and tenant in approver.brands:
        trail = message_trail(tenant, event_id)
    context = {
        "approver": approver, "trail": trail, "asked": asked, "dhaka": DHAKA,
        "tenant": tenant, "event_id": event_id, "refund_id": refund_id,
    }
    return templates.TemplateResponse(request, "audit.html", context, headers=PAGE_HEADERS)
