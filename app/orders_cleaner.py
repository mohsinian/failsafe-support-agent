"""Read the client's orders export, clean it, and record what was done to it.

The rule:

* If we cannot tell WHOSE order a row is (brand, order number, phone), reject it.
  Guessing an owner is how one customer ends up seeing another's order.
* If we cannot trust a DETAIL (amount, date, status, ...), keep the order, leave
  that detail empty, and name the problem in `review_reasons`.
"""

import csv
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import get_args

from app.phone import normalise_phone
from app.schemas import Tenant

ORDERS_CSV = Path(__file__).resolve().parents[1] / "assignment" / "fde-data-pack" / "orders.csv"

COLUMNS = ("order_id", "tenant", "phone", "item", "qty", "total_bdt", "order_date", "status", "payment")
TENANTS = get_args(Tenant)
STATUSES = ("placed", "packed", "shipped", "delivered", "cancelled")
PAYMENT_METHODS = {"bkash": "bKash", "card": "card", "cod": "COD"}
# The formats seen in the export. Slashed dates are day first.
DATE_FORMATS = {"%Y-%m-%d": "YYYY-MM-DD", "%d/%m/%Y": "DD/MM/YYYY", "%d %b %Y": "D Mon YYYY"}


@dataclass(frozen=True)
class Order:
    tenant: str
    order_id: str  # unique only within a brand
    phone: str
    item: str | None
    qty: int | None
    total_bdt: int | None  # whole taka, never a float
    order_date: date | None
    status: str | None
    payment: str | None
    review_reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class Finding:
    kind: str  # "fixed", "rejected" or "undecided"
    line: int  # line in the file; the header is line 1
    tenant: str
    order_id: str
    detail: str


@dataclass(frozen=True)
class CleaningResult:
    rows_read: int
    orders: list[Order]
    findings: list[Finding]
    phones_reformatted: int
    # How many loaded orders used each date format.
    date_formats: Counter
    # Slashed dates whose first number is over 12, so they cannot be month first.
    day_first_proof: int


def parse_date(raw: str) -> tuple[date, str] | None:
    """Return the date and the name of its format, or None if it is not a real date."""
    for pattern, name in DATE_FORMATS.items():
        try:
            return datetime.strptime(raw.strip(), pattern).date(), name
        except ValueError:
            continue
    return None


def _positive_int(raw: str) -> int | None:
    raw = raw.strip()
    if not re.fullmatch(r"[0-9]+", raw) or int(raw) == 0:
        return None
    return int(raw)


def _usual_unit_prices(rows: list[Mapping[str, str]]) -> dict[tuple[str, str], int]:
    """The most common price of one unit of each (brand, item), from the sound rows."""
    seen: defaultdict[tuple[str, str], Counter] = defaultdict(Counter)
    for row in rows:
        qty, total = _positive_int(row["qty"]), _positive_int(row["total_bdt"])
        if qty and total and total % qty == 0:
            seen[row["tenant"].strip().lower(), row["item"].strip()][total // qty] += 1
    return {key: prices.most_common(1)[0][0] for key, prices in seen.items()}


def _clean_row(line: int, row: Mapping[str, str], unit_prices: dict) -> tuple[Order | None, list[Finding]]:
    tenant = row["tenant"].strip().lower()
    order_id = row["order_id"].strip().upper()
    phone = normalise_phone(row["phone"])
    findings: list[Finding] = []
    reasons: list[str] = []

    def note(kind: str, detail: str) -> None:
        findings.append(Finding(kind, line, tenant, order_id, detail))

    def undecided(reason: str, detail: str) -> None:
        reasons.append(reason)
        note("undecided", detail)

    no_owner = None
    if tenant not in TENANTS:
        no_owner = f"unknown brand {row['tenant']!r}"
    elif not re.fullmatch(r"ORD-[0-9]+", order_id):
        no_owner = "bad order number"
    elif phone is None:
        # The number itself stays out of the report.
        no_owner = "phone number cannot be read, so the owner is unknown"
    if no_owner:
        note("rejected", no_owner)
        return None, findings

    item = row["item"].strip() or None
    if item is None:
        undecided("item_missing", "no item name")

    qty = _positive_int(row["qty"])
    if qty is None:
        undecided("qty_unreadable", "quantity is not a positive whole number")

    raw_total = row["total_bdt"].strip()
    total = _positive_int(raw_total)
    if total is None:
        usual = unit_prices.get((tenant, item))
        # A minus sign is only treated as a typo if the figure is otherwise exactly right.
        if qty and usual and raw_total == f"-{qty * usual}":
            total = qty * usual
            reasons.append("total_sign_corrected")
            note("fixed", f"total {raw_total} changed to {total}: {qty} x {item} at the usual {usual} each")
        else:
            undecided("total_unreadable", f"total {raw_total!r} is not a positive amount")

    parsed = parse_date(row["order_date"])
    order_date = parsed[0] if parsed else None
    if order_date is None:
        undecided("order_date_invalid", f"order date {row['order_date']!r} is not a real date")

    status = row["status"].strip().lower() or None
    if status not in STATUSES:
        undecided("status_unknown", "no status" if status is None else f"unknown status {status!r}")
        status = None

    payment = PAYMENT_METHODS.get(row["payment"].strip().lower())
    if payment is None:
        undecided("payment_unknown", "payment method is missing or unknown")

    order = Order(tenant, order_id, phone, item, qty, total, order_date, status, payment, tuple(reasons))
    return order, findings


def clean_orders(rows: Iterable[Mapping[str, str]]) -> CleaningResult:
    numbered = list(enumerate(rows, start=2))
    findings: list[Finding] = []

    # csv.DictReader marks a short row with None values and a long one with a None key.
    complete = []
    for line, row in numbered:
        if None in row or any(row.get(column) is None for column in COLUMNS):
            findings.append(Finding("rejected", line, "", "", "wrong number of columns"))
        else:
            complete.append((line, row))

    unit_prices = _usual_unit_prices([row for _, row in complete])

    # Group rows that claim to be the same order. Order numbers repeat across brands.
    groups = defaultdict(list)
    for line, row in complete:
        order, row_findings = _clean_row(line, row, unit_prices)
        if order is None:
            findings.extend(row_findings)
        else:
            groups[order.tenant, order.order_id].append((line, row, order, row_findings))

    kept = []
    for copies in groups.values():
        first_line, first_row, first_order, first_findings = copies[0]
        if any(order != first_order for _, _, order, _ in copies):
            lines = ", ".join(str(line) for line, _, _, _ in copies)
            findings.extend(
                Finding("rejected", line, order.tenant, order.order_id,
                        f"lines {lines} disagree about this order, so none is trusted")
                for line, _, order, _ in copies
            )
            continue
        kept.append((first_row, first_order))
        findings.extend(first_findings)
        findings.extend(
            Finding("rejected", line, order.tenant, order.order_id, f"duplicate of line {first_line}")
            for line, _, order, _ in copies[1:]
        )

    date_formats: Counter = Counter()
    day_first_proof = 0
    for row, order in kept:
        parsed = parse_date(row["order_date"])
        if parsed:
            day, name = parsed
            date_formats[name] += 1
            if name == "DD/MM/YYYY" and day.day > 12:
                day_first_proof += 1

    return CleaningResult(
        rows_read=len(numbered),
        orders=[order for _, order in kept],
        findings=sorted(findings, key=lambda finding: finding.line),
        phones_reformatted=sum(row["phone"] != order.phone for row, order in kept),
        date_formats=date_formats,
        day_first_proof=day_first_proof,
    )


def clean_file(path: Path = ORDERS_CSV) -> CleaningResult:
    # utf-8-sig also accepts the byte order mark that Excel adds.
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = set(COLUMNS) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path.name} is missing columns: {', '.join(sorted(missing))}")
        return clean_orders(reader)
