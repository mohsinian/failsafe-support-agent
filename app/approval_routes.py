"""Approving refunds: a JSON API, and one page that does the same.

Both call `refunds.decide`, so the rule "only one decision" lives in one place.

The browser sends a signed-in approver's name and token with every request,
including one a hostile website triggers (CSRF). The page's forms therefore
carry a secret token. The API only accepts a JSON body, which another website
cannot send without permission that we never give.
"""

import hmac
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, StrictBool

from app import refunds
from app.approvers import Approver, current_approver

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).resolve().parent / "templates")

Decision = Literal["approve", "reject", "retry"]
State = Literal["pending_approval", "approved", "sending", "succeeded", "rejected", "needs_review"]
# The page must not be shown inside another site's frame, or kept in a cache.
PAGE_HEADERS = {"X-Frame-Options": "DENY", "Cache-Control": "no-store"}


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Decision
    without_photo: StrictBool = False  # approve although the policy's photo has not arrived


def _already(refund: dict) -> str:
    by = f" by {refund['decided_by']}" if refund["decided_by"] else ""
    return f"Refund {refund['id']} is {refund['state']}{by}. Nothing was changed."


@router.get("/api/refunds")
def list_refunds(state: State = "pending_approval", approver: Approver = Depends(current_approver)):
    return {"refunds": refunds.list_refunds(approver.brands, [state])}


@router.post("/api/refunds/{refund_id}/decision")
def decide(refund_id: int, body: DecisionBody, approver: Approver = Depends(current_approver)):
    result, refund = refunds.decide(
        refund_id, body.decision, approver.name, approver.brands, body.without_photo
    )
    if result == "no_photo":
        raise HTTPException(409, f"Refund {refund_id} is for a damaged item and no photo has arrived. "
                                 "To approve it anyway, send without_photo: true.")
    if result == "not_found":
        raise HTTPException(404, "No such refund")
    if result == "conflict":
        raise HTTPException(409, _already(refund))
    return {"id": refund["id"], "state": refund["state"], "decided_by": refund["decided_by"]}


@router.get("/approvals")
def approvals_page(
    request: Request, message: str = "", approver: Approver = Depends(current_approver)
):
    context = {
        "approver": approver,
        "message": message,
        "waiting": refunds.list_refunds(approver.brands, ["pending_approval"]),
        "review": refunds.list_refunds(approver.brands, ["needs_review"]),
        "others": refunds.list_refunds(approver.brands, ["approved", "sending", "succeeded", "rejected"], limit=30),
    }
    return templates.TemplateResponse(request, "approvals.html", context, headers=PAGE_HEADERS)


@router.post("/approvals/{refund_id}")
def approvals_form(
    refund_id: int,
    decision: Decision = Form(),
    csrf: str = Form(),
    without_photo: bool = Form(False),
    approver: Approver = Depends(current_approver),
):
    if not hmac.compare_digest(csrf.encode(), approver.csrf_token.encode()):
        raise HTTPException(403, "This form has expired. Open the page again.")
    result, refund = refunds.decide(refund_id, decision, approver.name, approver.brands, without_photo)
    message = {"done": "saved", "conflict": "already", "not_found": "missing", "no_photo": "no_photo"}[result]
    # A redirect, so reloading the page does not send the form again.
    return RedirectResponse(f"/approvals?message={message}", status_code=303)


@router.get("/photos/{photo_id}")
def photo(photo_id: int, approver: Approver = Depends(current_approver)):
    """A customer's photo, for an approver of that brand."""
    picture = refunds.picture(photo_id, approver.brands)
    if picture is None:
        raise HTTPException(404, "No such photo")
    # Shown as a picture and as nothing else.
    headers = {**PAGE_HEADERS, "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'"}
    return Response(picture, media_type="image/jpeg", headers=headers)
