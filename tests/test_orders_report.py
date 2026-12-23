import re

from app.orders_cleaner import clean_file
from app.orders_report import REPORT, render_report


def test_committed_report_is_up_to_date():
    """If this fails, run `python -m app.orders_report` and commit the result."""
    assert REPORT.read_text(encoding="utf-8") == render_report(clean_file())


def test_report_contains_no_phone_numbers():
    assert not re.search(r"(\+?880|\b0)1[3-9][0-9-]{8,}", render_report(clean_file()))
