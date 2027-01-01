"""A low point's explanation as a ladder of the forecast-walk entries behind it.

The ladder is read off the SAME walk days the low came from (never a second
build_forecast call) and changes no number, only the explanation's shape:

    Checking now        the walk's balance at the close of `as_of`
    + Money in          every positive entry after that, through the low date
    - Bills             recurring bills paid from checking
    - Card payments     statement payoffs and cycle estimates
    - Other planned     transfers out, one-offs, savings, balance corrections

Opening rule. With the bank balance known (`bank_balance`, the same figure the
`checking_balance` reading shows: posted plus every live pending row) the
ladder starts on it and one `Forecast adjustments to today` row reconciles it
to the walk's balance at the close of `as_of`, each piece named:

- a pending credit (`<desc> · pending deposit not counted`): the bank balance
  holds it, the walk counts only pending card DEBITS, so it is negative;
- a pending non-card debit (`<desc> · pending charge not counted`): in the
  bank balance, left to the walk's projected bill, so it is positive;
- a walk line dated today that the bank balance does not hold (`<name> · not
  in bank balance yet`: payment sent/in transit);
- a card payoff replanned onto today after a same-day anchor (`<name> ·
  overdue, not posted yet`), named only when it explains the remaining gap;
- (projected entries dated on or before `as_of` that the walk still counts
  after its last moved checkpoint are NOT adjustments: they sit in their kind
  row as `<name> (<Mon D>) · estimate`, the label they had while ahead, so an
  unposted bill turning due does not move rows;)
- `Other difference`, only for any residual, so the ladder always replays.

Without `bank_balance` (callers that have no account) the ladder starts on the
walk's own balance as `Checking now`. Either way only entries after `as_of`
become Money in / Bills / Card payments / Other planned children. A day that
rolls over with nothing on it, and a bank balance that did not move, leave
every row and child unchanged, so the receipt diff stays empty.

Row labels are stable (no dates); child labels are `<entry> (<Mon D>)`, plus
` · estimate` when the entry is projected, so an estimate replaced by its
actual diffs as two parts. A checkpoint that moved the walked balance is a
`Balance correction (<Mon D>)` child of "Other planned".
"""
from __future__ import annotations

from datetime import date
from itertools import combinations
from decimal import Decimal
from typing import Callable, Sequence

from backend import schemas
from backend.services.explain import ExplainBuilder, replay

_MAX_OVERDUE_CANDIDATES = 8
_CARD_PREFIXES = ("CC Payment", "CC Estimate", "Payment in transit")


def _group(t: schemas.ForecastTransaction) -> str:
    if t.amount > 0:
        return "Money in"
    if t.is_cc_payment or t.is_cc_locked or t.name.startswith(_CARD_PREFIXES):
        return "Card payments"
    if t.recurring_item_id is not None and not t.is_transfer:
        return "Bills"
    return "Other planned"


def _is_card_line(t: schemas.ForecastTransaction) -> bool:
    return t.amount < 0 and (t.is_cc_payment or t.is_cc_locked or t.name.startswith(_CARD_PREFIXES))


def _last_anchor(days: list, opening_idx: int) -> int:
    """Index of the last day up to the opening day whose checkpoint moved the
    balance (-1 if none): entries on or before it are absorbed by that anchor."""
    return max((i for i in range(opening_idx + 1) if getattr(days[i], "anchor_moved", False)), default=-1)


def _adjustments(
    days: list[schemas.ForecastEntry], opening_idx: int, as_of: date,
    bank_balance: Decimal, pending_rows: Sequence, counted: Decimal,
) -> list[schemas.ExplainChild]:
    """Children that reconcile the bank balance to the walk's close-of-today
    balance less `counted` (the projected entries dated today or earlier, which
    the ladder lists in their kind rows); see the module docstring. They always
    sum to that difference."""
    opening = days[opening_idx]
    out: list[schemas.ExplainChild] = []
    named = [Decimal("0")]

    def _add(label: str, amount: Decimal) -> None:
        out.append(schemas.ExplainChild(label=label, amount=amount))
        named[0] += amount

    walk_pending = {t.name for t in opening.transactions if t.is_pending}
    for r in pending_rows:
        amount = Decimal(str(r.amount))
        if amount > 0:
            _add(f"{r.description} · pending deposit not counted", -amount)
        elif f"Pending: {r.description}" not in walk_pending:
            _add(f"{r.description} · pending charge not counted", -amount)
    pending_names = {f"Pending: {r.description}" for r in pending_rows}
    for t in opening.transactions:
        if t.is_pending and t.name not in pending_names:
            _add(f"{t.name} · not in bank balance yet", t.amount)
    # A card payoff replanned onto today after a same-day anchor (overdue,
    # unpaid): not actual, not pending, added after the anchor, so it is in the
    # walk balance but not in the bank's. Named only when it explains the
    # remaining difference exactly (a payoff due today that the anchor overrode
    # is not in the balance and must not be named; the rest stays in Other difference).
    residual = opening.projected_balance - bank_balance - counted - named[0]
    if _last_anchor(days, opening_idx) == opening_idx:
        overdue = [
            t for t in opening.transactions
            if not t.is_actual and not t.is_pending and _is_card_line(t)
        ]
        # Which of them are really in the balance: the smallest set of lines
        # whose sum is the whole gap (earliest lines first on a tie).
        candidates = overdue[:_MAX_OVERDUE_CANDIDATES]
        amounts = [t.amount for t in candidates]
        for size in range(1, len(candidates) + 1):
            match = next((c for c in combinations(range(len(candidates)), size)
                          if sum(amounts[i] for i in c) == residual), None)
            if match is not None:
                for i in match:
                    _add(f"{candidates[i].name} · overdue, not posted yet", amounts[i])
                residual -= sum(amounts[i] for i in match)
                break
    if residual:
        _add("Other difference", residual)
    return out


def low_point_ladder(
    days: list[schemas.ForecastEntry], low_date: date | None, *,
    as_of: date, title: str, note: str | None = None,
    start_label: str = "Checking now", note_on_result: bool = False,
    bank_balance: Decimal | None = None, pending_rows: Sequence = (),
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

    # Projected entries dated today or earlier that the walk still counts (after
    # the last checkpoint that moved the balance) stay in their kind row with the
    # same label they had while still ahead, so an unposted bill that becomes due
    # does not move rows between emails. Only with a bank balance to start from.
    counted_amounts: list[Decimal] = []
    if bank_balance is not None:
        for day in days[_last_anchor(days, opening_idx) + 1:opening_idx + 1]:
            for t in day.transactions:
                if t.is_actual or t.is_pending:
                    continue
                group = _group(t)
                _put(group, f"{t.name} ({day.date:%b %-d}) · estimate",
                     t.amount if group == "Money in" else -t.amount, child_note(t) if child_note else None)
                counted_amounts.append(t.amount)

    counted = sum(counted_amounts, Decimal("0"))

    for day in days[opening_idx + 1:low_idx + 1]:
        stamp = f"{day.date:%b %-d}"
        for t in day.transactions:
            group = _group(t)
            label = f"{t.name} ({stamp})" + ("" if t.is_actual else " · estimate")
            amount = t.amount if group == "Money in" else -t.amount
            _put(group, label, amount, child_note(t) if child_note else None)
        if getattr(day, "anchor_moved", False) and getattr(day, "anchor_delta", None) is not None:
            _put("Other planned", f"Balance correction ({stamp})", -day.anchor_delta, None)

    if bank_balance is None:
        builder = ExplainBuilder(title).start(
            start_label, opening.projected_balance, note=start_note,
            informational_children=start_informational_children,
        )
    else:
        builder = ExplainBuilder(title).start(
            "Bank balance", bank_balance, note=start_note,
            informational_children=start_informational_children,
        )
        adjustments = _adjustments(days, opening_idx, as_of, bank_balance, pending_rows, counted)
        if adjustments:
            builder.add(
                "Forecast adjustments to today", opening.projected_balance - bank_balance - counted,
                children=adjustments,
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
