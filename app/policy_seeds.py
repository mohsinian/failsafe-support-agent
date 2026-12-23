"""The first policy versions, written from the client's files in the data pack.

Aurora's file holds two policies: the original one and a notice that changes the
return window from 2026-11-15. They are two versions here, and the second is
restated in full so the model is never given two return windows at once.
"""

from datetime import date

from app.policies import CancelRule, Policy, PolicyRules, StatusRule

AURORA_V1 = """\
- Returns: within 7 days of delivery, unworn, with tags.
- Refunds go to the original payment method in 5-7 working days.
- Damaged items: full refund or exchange. Photo required.
"""

AURORA_V2 = """\
- Returns: within 3 days of delivery for sale items and 10 days for all others, unworn, with tags.
- Sarees are sale items during December.
- Refunds go to the original payment method in 5-7 working days.
- Damaged items: full refund or exchange. Photo required.
"""

BYTEKART_V1 = """\
- Cancellation: allowed until the order is shipped. After shipping, refuse delivery or request a return.
- Address change: only before shipping.
- Warranty: brand warranty as printed on the box. Support staff must not state a duration.
- Returns: 7 days, sealed box only, except for dead-on-arrival units.
"""

GREENLEAF_V1 = """\
- Food items cannot be returned. Damaged or expired items are refunded if reported within 24 hours.
- Delivery: 2-3 days in Dhaka, 4-6 days outside Dhaka.
- COD orders can be cancelled any time before delivery.
"""

BEFORE_SHIPPING = StatusRule(allow=["placed", "packed"], refuse=["shipped", "delivered"])

# Aurora says nothing about cancelling or changing an address: no rules for those.
AURORA_RULES = PolicyRules(damaged_items_need_photo=True)

SEEDS = (
    Policy("aurora", 1, date(2026, 3, 1), AURORA_V1, AURORA_RULES),
    Policy("aurora", 2, date(2026, 11, 15), AURORA_V2, AURORA_RULES),
    Policy(
        "bytekart", 1, date(2026, 10, 10), BYTEKART_V1,
        PolicyRules(
            cancel=CancelRule(cod=BEFORE_SHIPPING, prepaid=BEFORE_SHIPPING),
            address_change=BEFORE_SHIPPING,
            never_state_warranty_duration=True,
            suggest_return_after_shipping=True,
        ),
    ),
    # GreenLeaf only speaks about cancelling cash on delivery orders.
    Policy(
        "greenleaf", 1, date(2026, 9, 1), GREENLEAF_V1,
        PolicyRules(
            cancel=CancelRule(cod=StatusRule(allow=["placed", "packed", "shipped"], refuse=["delivered"])),
            change_of_mind_refunds="refused",
        ),
    ),
)
