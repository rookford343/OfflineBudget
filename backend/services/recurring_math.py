"""What one occurrence of each recurring frequency costs per month on average.

Deliberately NOT the same treatment as services/month_base (the Recurring
summary and the Dashboard's Leftover), which charges a yearly bill in full in
the month it lands. This is the "what does my life cost per
month" figure, so a yearly bill is a twelfth of itself.

Lives here rather than in routers/recurring.py so both the /recurring/breakdown
endpoint and the scenario impact figures read the same helper -- the two
screens then agree by construction, not because two implementations happen to
round the same way.
"""
from decimal import Decimal, ROUND_HALF_UP

from backend import models

MONTHLY_FACTOR = {
    models.RecurringFrequency.monthly: Decimal(1),
    models.RecurringFrequency.quarterly: Decimal(1) / Decimal(3),
    models.RecurringFrequency.yearly: Decimal(1) / Decimal(12),
    models.RecurringFrequency.weekly: Decimal(52) / Decimal(12),
    models.RecurringFrequency.biweekly: Decimal(26) / Decimal(12),
}


def bill_variance(actual: Decimal, projected: Decimal) -> Decimal:
    """An override's actual amount minus the item's projected amount."""
    return actual - projected


def monthly_equivalent(item, month: int | None = None) -> Decimal:
    """`item` is any object with `.amount` and `.frequency` -- a real
    RecurringItem or a transient one built from a scenario proposal.

    `month` (1-12) names the calendar month the figure is for. A seasonal
    item (active_months) is 0 in an off month and its normal figure in an
    active one -- deliberately NOT a smoothed average over the year. With no
    month the seasonal rule is not applied."""
    if month is not None and not models.active_in_month(item, month):
        return Decimal("0.00")
    factor = MONTHLY_FACTOR.get(item.frequency, Decimal(1))
    return (item.amount * factor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
