"""Brand policies: versions with a start date, and the rules the code reads.

Each version has two parts. `text` is what the model reads to answer questions.
`rules` is what the code obeys. A rule that is missing means "ask a person", so
a brand whose policy is silent about something never gets an invented answer.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from psycopg import Connection
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, field_validator

# Effective dates are Bangladesh dates. The country has no daylight saving.
DHAKA = timezone(timedelta(hours=6))

OrderStatus = Literal["placed", "packed", "shipped", "delivered", "cancelled"]


class _Strict(BaseModel):
    # A misspelt rule is an error, not a rule that is silently ignored.
    model_config = ConfigDict(extra="forbid")


class StatusRule(_Strict):
    """What to do at each order status. A status in neither list means handover."""

    allow: list[OrderStatus] = []
    refuse: list[OrderStatus] = []


class CancelRule(_Strict):
    cod: StatusRule | None = None
    prepaid: StatusRule | None = None

    # Cancelling a prepaid order pays it back, sometimes with no approval, so a
    # mistake in a new policy must not let a delivered order be "cancelled".
    @field_validator("cod", "prepaid")
    @classmethod
    def _only_before_delivery(cls, rule: StatusRule | None) -> StatusRule | None:
        if rule and {"delivered", "cancelled"} & set(rule.allow):
            raise ValueError("a delivered or cancelled order cannot be allowed to be cancelled")
        return rule


class PolicyRules(_Strict):
    cancel: CancelRule = CancelRule()
    address_change: StatusRule | None = None
    change_of_mind_refunds: Literal["refused"] | None = None
    damaged_items_need_photo: bool = False
    never_state_warranty_duration: bool = False
    # When a cancellation is refused, tell the customer a return is possible.
    suggest_return_after_shipping: bool = False


@dataclass(frozen=True)
class Policy:
    tenant: str
    version: int
    effective_from: date
    text: str
    rules: PolicyRules


def today_in_dhaka() -> date:
    return datetime.now(DHAKA).date()


def policy_in_force(conn: Connection, tenant: str, day: date) -> Policy | None:
    """The version with the latest start date that is not after `day`."""
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            """
            SELECT tenant, version, effective_from, text, rules
            FROM policy_versions
            WHERE tenant = %s AND effective_from <= %s
            ORDER BY effective_from DESC, version DESC
            LIMIT 1
            """,
            (tenant, day),
        ).fetchone()
    if row is None:
        return None
    return Policy(**{**row, "rules": PolicyRules.model_validate(row["rules"])})
