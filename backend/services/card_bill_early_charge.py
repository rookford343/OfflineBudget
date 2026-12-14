"""Card bills whose real charge already arrived before the bill's own date.

A card subscription often bills a few days before the day it is modelled on:
in Dec 2026 a bill modelled on the 8th showed up as a pending card charge on
the 2nd or 3rd, and in Nov 2026 the same bill had already posted by the 6th.
Until v18 a card bill counted as "already charged" only once its date passed
(budget_snapshot's `card_bills_charged`, matching the user's sheet's
SUMIF(...'<=' & DAY(...))). In the days between the early charge and the
bill's date the money was counted twice:

- the real charge was in the card's pending (or posted) figure, so it was
  inside the cycle estimate's `carried` and inside Left to Spend's card
  spending; and
- the bill was still "to come", so Safety Margin and Left to Spend subtracted
  it again (`cc_budget_total` with no add-back), and the Forecast tab's cycle
  estimate added it again as a subscription still to post before the close.

`early_charged_card_bills` names those occurrences so each caller can treat
them as charged. A link is only made on evidence, because a wrong link would
hide a bill that is still coming:

- the charge is on the same card as the bill;
- it is dated from `EARLY_CHARGE_DAYS` before the bill's date through `as_of`
  (the bill's date itself is still after `as_of`, otherwise the date rule
  already counts it);
- it is a posted charge already linked to this recurring item, or an
  unlinked posted or pending charge whose merchant shares a meaningful word
  with the bill's name (`import_service._shared_name_tokens`, the same
  evidence rule the importer uses) and whose amount is within 15% of the bill's amount
  (`import_service._AMOUNT_RATIO`, the checking-side bill tolerance: a fixed
  subscription varies by tax, not by tips);
- each charge settles at most one bill occurrence.

A name match on an aggregator word alone is not evidence: a card charge of
"APPLE.COM/BILL" shares only "apple" with a bill named "Apple TV+", and the
same charge could be any of a dozen Apple subscriptions. So for an unlinked
charge at least one shared word must be a non-aggregator word (`_AGGREGATORS`:
apple, amazon, google, paypal, square, ...); "ACME STREAM" still settles
"Acme Stream". A charge the importer already linked to the bill needs no name
evidence at all.

Only monthly, quarterly and yearly bills qualify: a weekly or biweekly bill's
previous occurrence sits inside the 7-day lookback, so a charge there cannot
be told apart from the last one.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from backend import models
from backend.services.import_service import _AMOUNT_RATIO, _shared_name_tokens

EARLY_CHARGE_DAYS = 7

_EARLY_FREQUENCIES = {
    models.RecurringFrequency.monthly,
    models.RecurringFrequency.quarterly,
    models.RecurringFrequency.yearly,
}


# Merchant words that name a billing platform, not what is being billed.
_AGGREGATORS = frozenset({
    "apple", "amazon", "amzn", "google", "paypal", "sq", "square", "microsoft",
})


def _name_evidence(merchant: str, bill_name: str) -> bool:
    """True when the merchant shares at least one non-aggregator word with the bill's name."""
    return any(t not in _AGGREGATORS for t in _shared_name_tokens(merchant, bill_name))


@dataclass(frozen=True)
class CardBill:
    """One card-linked bill occurrence, keyed by its natural (unshifted) date."""
    recurring_item_id: int
    card_id: int
    name: str
    due: date
    amount: Decimal


@dataclass(frozen=True)
class _Charge:
    key: tuple[str, int]
    card_id: int
    on: date
    amount: Decimal
    merchant: str
    recurring_item_id: int | None
    manual: bool = False


def _candidates(bills: list[CardBill], as_of: date) -> list[CardBill]:
    return [
        b for b in bills
        if b.recurring_item_id > 0  # a scenario's proposals are never charged
        and b.amount > 0
        and as_of < b.due <= as_of + timedelta(days=EARLY_CHARGE_DAYS)
    ]


def early_charged_card_bills(
    db: Session, user_id: int, bills: list[CardBill], as_of: date,
    *, include_pending: bool = True,
) -> set[tuple[int, date]]:
    """(recurring_item_id, due) for each bill in `bills` dated after `as_of`
    whose real charge has already appeared on its card. See the module
    docstring for the evidence rules. `include_pending=False` accepts posted
    charges only, for a caller (the weekly pacer) whose spend figure holds
    posted card rows and not the pending feed."""
    return set(early_charge_dates(db, user_id, bills, as_of, include_pending=include_pending))


@dataclass(frozen=True)
class EarlyCharge:
    """The charge that settled one early-charged bill: the date it arrived and
    whether it is a posted row (a pending one is always inside the card's
    pending figure; a posted one is inside its balance only once the balance
    has been refreshed since)."""
    on: date
    posted: bool
    # A posted row typed in by hand: add_card_transaction raises the card's
    # balance directly, so the balance already holds it whatever its stamp says.
    manual: bool = False


def early_charge_dates(
    db: Session, user_id: int, bills: list[CardBill], as_of: date,
    *, include_pending: bool = True,
) -> dict[tuple[int, date], date]:
    """`early_charged_card_bills` with the date each settling charge arrived,
    for a caller that shows it (the Upcoming Bills list)."""
    return {
        key: charge.on
        for key, charge in early_charges(db, user_id, bills, as_of, include_pending=include_pending).items()
    }


def early_charges(
    db: Session, user_id: int, bills: list[CardBill], as_of: date,
    *, include_pending: bool = True,
) -> dict[tuple[int, date], EarlyCharge]:
    """`early_charge_dates` with each settling charge's kind, for the caller
    (Safety Margin) that must know whether the card's balance holds it."""
    candidates = _candidates(bills, as_of)
    if not candidates:
        return {}

    item_ids = {b.recurring_item_id for b in candidates}
    frequencies = dict(
        db.query(models.RecurringItem.id, models.RecurringItem.frequency).filter(
            models.RecurringItem.user_id == user_id,
            models.RecurringItem.id.in_(item_ids),
        ).all()
    )
    candidates = [b for b in candidates if frequencies.get(b.recurring_item_id) in _EARLY_FREQUENCIES]
    if not candidates:
        return {}

    card_ids = {b.card_id for b in candidates}
    earliest = min(b.due for b in candidates) - timedelta(days=EARLY_CHARGE_DAYS)

    posted = db.query(models.CreditCardTransaction).filter(
        models.CreditCardTransaction.user_id == user_id,
        models.CreditCardTransaction.card_id.in_(card_ids),
        models.CreditCardTransaction.date >= earliest,
        models.CreditCardTransaction.date <= as_of,
        models.CreditCardTransaction.amount > 0,
    ).all()
    pending = db.query(models.CardPendingTransaction).filter(
        models.CardPendingTransaction.user_id == user_id,
        models.CardPendingTransaction.card_id.in_(card_ids),
        models.CardPendingTransaction.date >= earliest,
        models.CardPendingTransaction.date <= as_of,
        models.CardPendingTransaction.amount > 0,
    ).all() if include_pending else []
    charges = [
        _Charge(("posted", t.id), t.card_id, t.date, Decimal(str(t.amount)), t.merchant or "", t.recurring_item_id,
                manual=t.source == models.CardTransactionSource.manual)
        for t in posted
    ] + [
        _Charge(("pending", p.id), p.card_id, p.date, Decimal(str(p.amount)), p.merchant or "", None)
        for p in pending
    ]
    # Linked charges first, so a link is never spent on a name-only match.
    charges.sort(key=lambda c: (c.recurring_item_id is None, c.on, c.key))

    lo, hi = _AMOUNT_RATIO
    used: set[tuple[str, int]] = set()
    out: dict[tuple[int, date], EarlyCharge] = {}
    for bill in sorted(candidates, key=lambda b: (b.due, b.recurring_item_id)):
        window_start = bill.due - timedelta(days=EARLY_CHARGE_DAYS)
        for charge in charges:
            if charge.key in used or charge.card_id != bill.card_id:
                continue
            if not (window_start <= charge.on <= as_of):
                continue
            if charge.recurring_item_id is not None:
                if charge.recurring_item_id != bill.recurring_item_id:
                    continue  # the importer linked it to another bill
            elif not (_name_evidence(charge.merchant, bill.name) and lo <= charge.amount / bill.amount <= hi):
                continue
            used.add(charge.key)
            out[(bill.recurring_item_id, bill.due)] = EarlyCharge(charge.on, charge.key[0] == "posted", charge.manual)
            break
    return out
