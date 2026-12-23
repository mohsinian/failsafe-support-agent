"""Write the orders cleaning report. Run `python -m app.orders_report`.

No phone numbers go into the report: it is meant to be shared.
"""

from collections import defaultdict
from pathlib import Path

from app.orders_cleaner import CleaningResult, clean_file

REPORT = Path(__file__).resolve().parents[1] / "docs" / "orders-cleaning-report.md"


def render_report(result: CleaningResult) -> str:
    by_kind = defaultdict(list)
    for finding in result.findings:
        by_kind[finding.kind].append(finding)
    fixed, rejected, undecided = by_kind["fixed"], by_kind["rejected"], by_kind["undecided"]
    open_orders = {(finding.tenant, finding.order_id) for finding in undecided}

    formats = result.date_formats
    slashed = formats["DD/MM/YYYY"]
    converted = slashed + formats["D Mon YYYY"]

    lines = [
        "# Orders cleaning report",
        "",
        "Source: the client's `orders.csv`. This file is generated: run `python -m app.orders_report` to rebuild it.",
        "",
        "**Rule used.** If we cannot tell whose order a row is, we reject it. If we cannot trust a detail, "
        "we keep the order, leave that detail empty and flag it.",
        "",
        "## Summary",
        "",
        "| | Count |",
        "|---|---|",
        f"| Rows in the file | {result.rows_read} |",
        f"| Orders kept | {len(result.orders)} |",
        f"| Rows rejected | {len(rejected)} |",
        f"| Values repaired (beyond formatting) | {len(fixed)} |",
        f"| Orders with something we could not decide | {len(open_orders)} |",
        "",
        "## Fixed",
        "",
        f"- **Phone numbers:** {result.phones_reformatted} rewritten as `+8801XXXXXXXXX`.",
        f"- **Dates:** {converted} converted to `YYYY-MM-DD` ({slashed} were `DD/MM/YYYY`, "
        f"{formats['D Mon YYYY']} were `D Mon YYYY`).",
        f"- **Day or month first:** {result.day_first_proof} of the {slashed} slashed dates start with a number "
        f"above 12, so they are day first. We assume the other {slashed - result.day_first_proof} are too.",
    ]
    lines += [f"- **{f.tenant} {f.order_id}** (line {f.line}): {f.detail}." for f in fixed]

    lines += ["", "## Rejected", "", "| Line | Brand | Order | Why |", "|---|---|---|---|"]
    lines += [f"| {f.line} | {f.tenant} | {f.order_id} | {f.detail} |" for f in rejected]

    lines += ["", "## Could not decide", ""]
    problems = defaultdict(lambda: defaultdict(list))  # problem -> brand -> order numbers
    for finding in undecided:
        problems[finding.detail][finding.tenant].append(finding.order_id)
    for problem, brands in problems.items():
        count = sum(len(orders) for orders in brands.values())
        lines += [f"### {problem[0].upper()}{problem[1:]} ({count})", ""]
        lines += [f"- {brand}: {', '.join(sorted(orders))}" for brand, orders in sorted(brands.items())]
        lines += [""]

    brands_per_number = defaultdict(set)
    brands_per_phone = defaultdict(set)
    for order in result.orders:
        brands_per_number[order.order_id].add(order.tenant)
        brands_per_phone[order.phone].add(order.tenant)
    shared_numbers = sum(len(brands) > 1 for brands in brands_per_number.values())
    shared_phones = sum(len(brands) > 1 for brands in brands_per_phone.values())
    cancelled_prepaid = sum(o.status == "cancelled" and o.payment in ("bKash", "card") for o in result.orders)

    lines += [
        "## What the export does not contain",
        "",
        "- **Delivery date.** Return windows run from delivery, and only the order date is recorded.",
        "- **Delivery address.** There is no current address to confirm or compare when a customer changes it.",
        f"- **Refund history.** {cancelled_prepaid} cancelled orders were paid by bKash or card. "
        "The file does not say whether that money was returned.",
        "",
        "## Identity",
        "",
        f"- {shared_numbers} of {len(brands_per_number)} order numbers are used by more than one brand, "
        "so an order is identified by brand and order number together.",
        f"- {shared_phones} phone numbers have orders with more than one brand, "
        "so a phone number alone does not say which orders a customer may see.",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(render_report(clean_file()), encoding="utf-8", newline="\n")
    print(f"Wrote {REPORT}")
