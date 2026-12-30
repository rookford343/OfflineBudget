"""Constant-expense filter for the Spending tab (context only).

A "constant" spend row is one the user has no say over this month: a bill
that is the same every time. `variable_only` hides those so the page shows
only the spending that can still change. Nothing here feeds the forecast,
Safety Margin, Left to Spend, budgets, digests or emails; with the flag off
every caller gets exactly the rows `classified_rows` returns.
"""
from collections.abc import Callable
from datetime import date

from sqlalchemy.orm import Session

from backend import models
from backend.services.real_spend import ClassifiedRow, classified_rows


def constant_predicate(db: Session, user_id: int) -> Callable[[ClassifiedRow], bool]:
    """Returns a closure that is True when a spend row is constant.

    Constant iff the row is NOT linked to a Recurring item with
    `amount_varies` (a utility bill that moves each month stays visible), AND
    either its own category is not discretionary (the category's own flag, the
    same rule /spending/by-category uses for `discretionary_actual`) or it is
    linked to a Recurring item. Uncategorized rows with no recurring link are
    variable. One query, made up front.
    """
    varying_ids = {
        item_id for (item_id,) in db.query(models.RecurringItem.id).filter(
            models.RecurringItem.user_id == user_id,
            models.RecurringItem.amount_varies.is_(True),
        )
    }

    def is_constant(r: ClassifiedRow) -> bool:
        item_id = r.row.recurring_item_id
        if item_id is not None and item_id in varying_ids:
            return False
        if item_id is not None:
            return True
        category = r.row.category
        return category is not None and not category.is_discretionary

    return is_constant


def spend_rows(
    db: Session, user_id: int, start: date, end: date, *, variable_only: bool = False, **filters,
) -> list[ClassifiedRow]:
    """Rows the real-spending rule (services/real_spend.py) calls spend, with
    their signed amounts (refunds negative). Every Spending page chart reads
    through this, so a bar, its drill-down and the category view agree. With
    `variable_only`, constant expenses are dropped as well."""
    rows = [r for r in classified_rows(db, user_id, start, end, **filters) if r.verdict.kind == "spend"]
    if not variable_only:
        return rows
    is_constant = constant_predicate(db, user_id)
    return [r for r in rows if not is_constant(r)]
