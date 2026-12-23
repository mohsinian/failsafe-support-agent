"""The first tests use the real export; the rest use rows it does not contain."""

import re
from datetime import date

import pytest

from app.orders_cleaner import clean_file, clean_orders

REAL = clean_file()
BY_KEY = {(order.tenant, order.order_id): order for order in REAL.orders}


def row(**changes):
    sound = {
        "order_id": "ORD-1",
        "tenant": "aurora",
        "phone": "01711000001",
        "item": "Saree",
        "qty": "2",
        "total_bdt": "200",
        "order_date": "2026-12-01",
        "status": "placed",
        "payment": "card",
    }
    return sound | changes


def findings_of(result, kind):
    return [finding for finding in result.findings if finding.kind == kind]


def test_only_the_duplicate_row_is_rejected():
    assert (REAL.rows_read, len(REAL.orders)) == (185, 184)
    [rejected] = findings_of(REAL, "rejected")
    assert (rejected.line, rejected.tenant, rejected.order_id) == (182, "aurora", "ORD-1010")


def test_every_phone_is_in_one_format():
    assert all(re.fullmatch(r"\+8801[3-9][0-9]{8}", order.phone) for order in REAL.orders)


def test_the_negative_total_is_corrected_and_flagged():
    order = BY_KEY["aurora", "ORD-1005"]
    assert order.total_bdt == 13600
    assert order.review_reasons == ("total_sign_corrected",)


def test_the_impossible_date_is_left_empty():
    order = BY_KEY["bytekart", "ORD-1010"]
    assert order.order_date is None
    assert "order_date_invalid" in order.review_reasons


def test_a_missing_status_is_never_guessed():
    unknown = [order for order in REAL.orders if order.status is None]
    assert len(unknown) == 26
    assert all("status_unknown" in order.review_reasons for order in unknown)


def test_the_same_order_number_in_two_brands_stays_two_orders():
    assert BY_KEY["aurora", "ORD-2001"].phone == "+8801711000001"
    assert BY_KEY["bytekart", "ORD-2001"].phone == "+8801711000003"


@pytest.mark.parametrize(
    "changes",
    [{"phone": "12345"}, {"tenant": "someone-else"}, {"order_id": "2001"}, {"payment": None}],
    ids=["phone", "brand", "order number", "short row"],
)
def test_a_row_without_a_sure_owner_is_rejected(changes):
    result = clean_orders([row(**changes)])
    assert result.orders == []
    assert len(findings_of(result, "rejected")) == 1


def test_rows_that_disagree_are_all_rejected():
    result = clean_orders([row(), row(phone="01711000002")])
    assert result.orders == []
    assert len(findings_of(result, "rejected")) == 2


def test_the_same_order_written_two_ways_is_one_order():
    result = clean_orders([row(), row(phone="+8801711000001", order_date="01/12/2026")])
    assert len(result.orders) == 1


def test_a_negative_total_we_cannot_explain_is_not_repaired():
    result = clean_orders([row(order_id="ORD-1"), row(order_id="ORD-2", total_bdt="-999")])
    assert result.orders[1].total_bdt is None
    assert result.orders[1].review_reasons == ("total_unreadable",)


def test_slashed_dates_are_day_first():
    [order] = clean_orders([row(order_date="02/12/2026")]).orders
    assert order.order_date == date(2026, 12, 2)
