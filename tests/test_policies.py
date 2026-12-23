"""Which policy version applies, and what its rules say."""

from datetime import date

import psycopg
import pytest
from pydantic import ValidationError

from app.db import OPS_ROLE, role_password, role_url
from app.policies import PolicyRules, policy_in_force
from app.policy_seeds import SEEDS

RULES = {(p.tenant, p.version): p.rules for p in SEEDS}


@pytest.mark.parametrize(
    "day, version",
    [(date(2026, 3, 1), 1), (date(2026, 11, 14), 1), (date(2026, 11, 15), 2), (date(2027, 1, 1), 2)],
)
def test_aurora_version_in_force(owner_url, day, version):
    with psycopg.connect(owner_url) as conn:
        assert policy_in_force(conn, "aurora", day).version == version


def test_there_is_no_policy_before_the_first_one(owner_url):
    with psycopg.connect(owner_url) as conn:
        assert policy_in_force(conn, "aurora", date(2026, 2, 28)) is None


def test_a_new_version_waits_for_its_date_and_the_highest_number_wins(owner_url):
    insert = (
        "INSERT INTO policy_versions (tenant, version, effective_from, text, rules, created_by) "
        "VALUES ('aurora', %s, '2026-12-30', 'x', '{}', 'test')"
    )
    with psycopg.connect(role_url(owner_url, OPS_ROLE)) as conn:
        conn.execute(insert, (3,))
        conn.execute(insert, (4,))
        assert policy_in_force(conn, "aurora", date(2026, 12, 29)).version == 2
        assert policy_in_force(conn, "aurora", date(2026, 12, 30)).version == 4
        conn.rollback()


def test_rules_follow_what_each_policy_actually_says():
    # Aurora says nothing about cancelling or addresses, so a person decides.
    for version in (1, 2):
        assert RULES["aurora", version] == PolicyRules(damaged_items_need_photo=True)

    bytekart = RULES["bytekart", 1]
    for rule in (bytekart.cancel.cod, bytekart.cancel.prepaid, bytekart.address_change):
        assert (rule.allow, rule.refuse) == (["placed", "packed"], ["shipped", "delivered"])

    greenleaf = RULES["greenleaf", 1]
    assert greenleaf.cancel.cod.allow == ["placed", "packed", "shipped"]
    assert greenleaf.cancel.prepaid is None
    assert greenleaf.address_change is None
    assert greenleaf.change_of_mind_refunds == "refused"


def test_a_misspelt_rule_is_rejected():
    with pytest.raises(ValidationError):
        PolicyRules.model_validate({"cancle": {}})


def test_role_passwords_are_stable_and_differ_between_roles():
    url = "postgresql://owner:secret@localhost/db"
    assert role_password(url, "agent_customer") == role_password(url, "agent_customer")
    assert role_password(url, "agent_customer") != role_password(url, "agent_ops")
    with pytest.raises(ValueError):
        role_password("postgresql://owner@localhost/db", "agent_customer")
