"""Numbers and alerts for each brand, from what the app already records.

Read-only, and every query is limited to the brands passed in. There is no
separate monitoring service: the tables behind the audit view are enough.
"""

from dataclasses import dataclass
from decimal import Decimal

from app import db, llm, payments
from app.config import settings

COST_CAP_USD = Decimal("0.005")  # per message on average: the limit set for this service
APPROVAL_WAIT_HOURS = 4
# The share of model requests failing in the last hour. Below a few requests,
# one bad answer would look like an outage.
FAILING_WARNING, FAILING_CRITICAL, FAILING_MIN_REQUESTS = 0.2, 0.5, 4

# What a request to a model can end in without anything being wrong.
NOT_FAILURES = ["ok", "no clear speech"]

EMPTY = {
    "messages": 0, "median_seconds": None, "slow_seconds": None,
    "requests": 0, "failed": 0, "cost_usd": Decimal(0), "without_model": 0, "handed_over": 0,
    "waiting": 0, "waiting_bdt": 0, "oldest_hours": None, "without_photo": 0,
    "paying": 0, "retrying": 0, "needs_person": 0, "stuck": 0,
}

# Each query gives one row per brand. The first four count over the last N hours.
SINCE = "now() - make_interval(hours => %(hours)s)"
QUERIES = (
    # Messages, and the seconds from arrival to a saved reply: the middle one and the 95th of 100.
    f"""
    SELECT tenant, count(*) AS messages,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at - received_at)::float8)
               AS median_seconds,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at - received_at)::float8)
               AS slow_seconds
    FROM events WHERE tenant = ANY(%(brands)s) AND received_at >= {SINCE} GROUP BY tenant
    """,
    f"""
    SELECT tenant, count(*) AS requests, sum(cost_usd) AS cost_usd,
           count(*) FILTER (WHERE result <> ALL(%(fine)s)) AS failed
    FROM llm_calls WHERE tenant = ANY(%(brands)s) AND at >= {SINCE} GROUP BY tenant
    """,
    f"""
    SELECT tenant, count(*) AS without_model
    FROM audit_log WHERE tenant = ANY(%(brands)s) AND at >= {SINCE}
      AND actor = 'agent' AND inputs->>'understood_by' = 'keyword_rules' GROUP BY tenant
    """,
    f"""
    SELECT tenant, count(*) AS handed_over
    FROM handovers WHERE tenant = ANY(%(brands)s) AND created_at >= {SINCE} GROUP BY tenant
    """,
    # As things are now.
    """
    SELECT tenant,
           count(*) FILTER (WHERE state = 'pending_approval') AS waiting,
           coalesce(sum(amount_bdt) FILTER (WHERE state = 'pending_approval'), 0) AS waiting_bdt,
           (extract(epoch FROM now() - min(created_at) FILTER (WHERE state = 'pending_approval'))
               / 3600)::float8 AS oldest_hours,
           count(*) FILTER (WHERE state = 'pending_approval' AND needs_photo AND NOT EXISTS (
               SELECT 1 FROM photos p WHERE p.tenant = r.tenant AND p.order_id = r.order_id)) AS without_photo,
           count(*) FILTER (WHERE state IN ('approved', 'sending')) AS paying,
           count(*) FILTER (WHERE state = 'sending' AND attempts >= 3) AS retrying,
           count(*) FILTER (WHERE state = 'needs_review') AS needs_person
    FROM refunds r WHERE tenant = ANY(%(brands)s) GROUP BY tenant
    """,
    """
    SELECT tenant, count(*) AS stuck FROM events
    WHERE tenant = ANY(%(brands)s) AND state = 'processing' AND lease_until < now() - interval '5 minutes'
    GROUP BY tenant
    """,
)


def per_brand(brands: list[str], hours: int) -> dict[str, dict]:
    """Every number for each brand. A brand with nothing to count has zeroes."""
    numbers = {brand: dict(EMPTY) for brand in brands}
    values = {"brands": brands, "hours": hours, "fine": NOT_FAILURES}
    with db.ops_session() as conn:
        for query in QUERIES:
            for row in conn.execute(query, values).fetchall():
                numbers[row.pop("tenant")].update(row)
    for brand in numbers.values():
        brand["cost_per_message"] = brand["cost_usd"] / brand["messages"] if brand["messages"] else None
    return numbers


def what_failed(brands: list[str], hours: int) -> dict[str, list[dict]]:
    """Why model requests failed and why people were needed, most frequent first."""
    values = {"brands": brands, "hours": hours, "fine": NOT_FAILURES}
    with db.ops_session() as conn:
        models = conn.execute(
            f"SELECT tenant, model, result, count(*) AS n FROM llm_calls "
            f"WHERE tenant = ANY(%(brands)s) AND at >= {SINCE} AND result <> ALL(%(fine)s) "
            "GROUP BY tenant, model, result ORDER BY n DESC, tenant LIMIT 20", values
        ).fetchall()
        handovers = conn.execute(
            f"SELECT tenant, reason, count(*) AS n FROM handovers "
            f"WHERE tenant = ANY(%(brands)s) AND created_at >= {SINCE} "
            "GROUP BY tenant, reason ORDER BY n DESC, tenant LIMIT 20", values
        ).fetchall()
    return {"models": models, "handovers": handovers}


@dataclass(frozen=True)
class Alert:
    level: str  # "critical" or "warning"
    brand: str | None  # None: not about one brand
    text: str


def alert_rules(hour: dict, day: dict, budget_used: float, payments_ok: bool) -> list[Alert]:
    """What is wrong, from the numbers for the last hour and the last day. Critical first."""
    found = []

    def alert(level: str, brand: str | None, text: str) -> None:
        found.append(Alert(level, brand, text))

    requests = sum(numbers["requests"] for numbers in hour.values())
    failed = sum(numbers["failed"] for numbers in hour.values())
    if requests >= FAILING_MIN_REQUESTS and failed / requests >= FAILING_WARNING:
        level = "critical" if failed / requests >= FAILING_CRITICAL else "warning"
        alert(level, None, f"{failed} of {requests} model requests failed in the last hour.")
    if budget_used >= 1:
        alert("critical", None, "Today's model budget is used up: only keyword rules until midnight.")
    elif budget_used >= 0.8:
        alert("warning", None, f"{budget_used:.0%} of today's model budget is used.")
    if not payments_ok:
        alert("warning", None, "The payment provider does not answer. Approved refunds wait and are tried again.")

    for brand, now in hour.items():
        if now["needs_person"]:
            alert("critical", brand, f"Refunds that need a person: {now['needs_person']}. "
                                     "The provider did not confirm them.")
        if now["retrying"]:
            alert("warning", brand, f"Payments that have been tried 3 times or more: {now['retrying']}.")
        if now["without_model"]:
            alert("warning", brand, f"Messages read without a model in the last hour: {now['without_model']}. "
                                    "Nothing was changed for them.")
        if (now["oldest_hours"] or 0) >= APPROVAL_WAIT_HOURS:
            alert("warning", brand, f"A refund has waited {now['oldest_hours']:.0f} hours for approval "
                                    f"({now['waiting']} waiting).")
        if now["stuck"]:
            alert("warning", brand, f"Messages left unfinished: {now['stuck']}. A redelivery completes them.")
        cost = day[brand]["cost_per_message"]
        if cost and cost > COST_CAP_USD:
            alert("warning", brand, f"A message has cost USD {cost:.4f} on average today, over {COST_CAP_USD}.")
    return sorted(found, key=lambda a: a.level != "critical")


def budget_used() -> float:
    spent, budget = float(llm.spent_today()), settings.llm_daily_budget_usd
    return spent / budget if budget > 0 else 1.0


def alerts(brands: list[str]) -> list[Alert]:
    return alert_rules(per_brand(brands, 1), per_brand(brands, 24), budget_used(), payments.reachable())
