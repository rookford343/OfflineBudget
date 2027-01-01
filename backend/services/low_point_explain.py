"""A low point's explanation as a ladder of the forecast-walk entries behind it.

The ladder is read off the SAME walk days the low came from (never a second
build_forecast call) and changes no number, only the explanation's shape:

    Checking now        the walk's balance at the close of `as_of`
    + Money in          every positive entry after that, through the low date
    - Bills             recurring bills paid from checking
    - Card payments     statement payoffs and cycle estimates
    - Other planned     transfers out, one-offs, savings, balance corrections

Opening rule (why a plain day rollover does not churn): the walk anchors each
day to its checkpoint, so the balance on `as_of` already holds everything
posted through today (and today's pending lines). Entries dated on or before
`as_of` are therefore inside "Checking now" and are not listed; only entries
after `as_of` are children. A day that rolls over with nothing on it leaves
every row and child unchanged, so the receipt diff stays empty.

Row labels are stable (no dates); child labels are `<entry> (<Mon D>)`, plus
` · estimate` when the entry is projected, so an estimate replaced by its
actual diffs as two parts. A checkpoint that moved the walked balance is a
`Balance correction (<Mon D>)` child of "Other planned".
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Callable

from backend import schemas
from backend.services.explain import ExplainBuilder, replay

_CARD_PREFIXES = ("CC Payment", "CC Estimate", "Payment in transit")


def _group(t: schemas.ForecastTransaction) -> str:
    if t.amount > 0:
        return "Money in"
    if t.is_cc_payment or t.is_cc_locked or t.name.startswith(_CARD_PREFIXES):
        return "Card payments"
    if t.recurring_item_id is not None and not t.is_transfer:
        return "Bills"
    return "Other planned"


def low_point_ladder(
    days: list[schemas.ForecastEntry], low_date: date | None, *,
    as_of: date, title: str, note: str | None = None,
    start_label: str = "Checking now", note_on_result: bool = False,
    child_note: Callable[[schemas.ForecastTransaction], str | None] | None = None,
    start_note: str | None = None,
    start_informational_children: list[schemas.ExplainChild] | None = None,
) -> schemas.Explanation | None:
    """The ladder for the low on `low_date`, or None when the walk cannot be
    replayed to that day's balance exactly (the caller then keeps its single
    row). `note` is attached to the result row when `note_on_result`, else to the
    last row before it (a caller that keeps adding rows below, like Safety Margin)."""
    if low_date is None or not days:
        return None
    opening_idx = max((i for i, d in enumerate(days) if d.date <= as_of), default=0)
    low_idx = next((i for i, d in enumerate(days) if d.date == low_date), None)
    if low_idx is None or low_idx < opening_idx:
        return None
    opening = days[opening_idx]

    # group -> {child label: [amount in the row's own direction, note]}
    groups: dict[str, dict[str, list]] = {g: {} for g in ("Money in", "Bills", "Card payments", "Other planned")}

    totals = {g: [Decimal("0")] for g in groups}

    def _put(group: str, label: str, amount: Decimal, child_note_text: str | None) -> None:
        slot = groups[group].setdefault(label, [Decimal("0"), child_note_text])
        slot[0] += amount
        totals[group][0] += amount

    for day in days[opening_idx + 1:low_idx + 1]:
        stamp = f"{day.date:%b %-d}"
        for t in day.transactions:
            group = _group(t)
            label = f"{t.name} ({stamp})" + ("" if t.is_actual else " · estimate")
            amount = t.amount if group == "Money in" else -t.amount
            _put(group, label, amount, child_note(t) if child_note else None)
        if day.anchor_moved and day.anchor_delta is not None:
            _put("Other planned", f"Balance correction ({stamp})", -day.anchor_delta, None)

    builder = ExplainBuilder(title).start(
        start_label, opening.projected_balance, note=start_note,
        informational_children=start_informational_children,
    )
    for group, items in groups.items():
        if not items:
            continue
        children = [
            schemas.ExplainChild(label=label, amount=amt, note=n)
            for label, (amt, n) in items.items()
        ]
        total = totals[group][0]
        (builder.add if group == "Money in" else builder.subtract)(group, total, children=children)
    if note and not note_on_result:
        builder.rows[-1].note = note if builder.rows[-1].note is None else f"{builder.rows[-1].note} {note}"

    explanation = builder.build(days[low_idx].projected_balance)
    if note and note_on_result:
        explanation.rows[-1].note = note
    if replay(explanation) != days[low_idx].projected_balance:
        return None
    return explanation
