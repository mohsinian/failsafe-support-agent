"""The dashboard, its JSON, and a status address for an uptime pinger."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app import dashboard, db
from app.approval_routes import PAGE_HEADERS, templates
from app.approvers import BRANDS, Approver, current_approver

router = APIRouter()

PERIODS = {1: "24 hours", 7: "7 days", 30: "30 days"}
Days = Query(1, ge=1, le=30)


def _view(brands: list[str], days: int) -> dict:
    return {
        "brands": brands,
        "days": days,
        "numbers": dashboard.per_brand(brands, days * 24),
        "problems": dashboard.what_failed(brands, days * 24),
        "alerts": dashboard.alerts(brands),
        "budget_used": dashboard.budget_used(),
    }


@router.get("/api/dashboard")
def dashboard_json(days: int = Days, approver: Approver = Depends(current_approver)):
    return _view(approver.brands, days)


@router.get("/dashboard")
def dashboard_page(request: Request, days: int = Days, approver: Approver = Depends(current_approver)):
    context = {**_view(approver.brands, days), "approver": approver, "periods": PERIODS}
    return templates.TemplateResponse(request, "dashboard.html", context, headers=PAGE_HEADERS)


@router.get("/alerts")
def alert_status():
    """For an uptime pinger: 503 while something critical is wrong, so that it sends an email.

    No sign-in, so it says how many alerts there are and nothing about them.
    """
    if db.ops_pool is None:
        raise HTTPException(503, "No database is configured")
    found = dashboard.alerts(list(BRANDS))
    critical = sum(alert.level == "critical" for alert in found)
    body = {"critical": critical, "warning": len(found) - critical}
    return JSONResponse(body, status_code=503 if critical else 200)
