import pytest

from app.phone import normalise_phone


@pytest.mark.parametrize(
    "raw",
    ["+8801716252221", "8801716252221", "01716252221", "01716-252221", "+880 1716 252221"],
)
def test_every_known_format_becomes_the_same_number(raw):
    assert normalise_phone(raw) == "+8801716252221"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "1716252221",  # no leading 0 or country code
        "0171625222",  # too short
        "017162522211",  # too long
        "01216252221",  # not a mobile prefix
        "+15551234567",  # another country
        "০১৭১৬২৫২২২১",  # Bangla digits
        "01716252221 and also 01711000001",
    ],
)
def test_anything_else_is_refused(raw):
    assert normalise_phone(raw) is None
