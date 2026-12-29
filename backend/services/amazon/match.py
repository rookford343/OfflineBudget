"""Match Amazon shipments (and refunds) to card/checking charges.

Context only: matching writes `matched_*` / `charge_date` on Amazon rows and
never touches a card or checking transaction row. A "shipment" is the set of
items of one order that shipped on one date -- Amazon charges once per shipment.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from itertools import combinations
from typing import Literal

from sqlalchemy.orm import Session

from backend import models

AMAZON_RETAIL_PATTERNS = ("AMAZON", "AMZN MKTP", "AMZN.COM", "AMAZON.COM")
AMAZON_EXCLUDE_PATTERNS = (
    "WHOLE FOODS", "WHOLEFDS", "PRIME VIDEO", "AMAZON PRIME", "KINDLE", "AUDIBLE", "AMZN DIGITAL",
    # Amazon Store Card bill payments (Synchrony issues the card), not orders.
    "PAYMENT", "PAYMNT", "PYMT", "SYNCB",
)

TOLERANCE = Decimal("0.01")
SHIP_WINDOW = (-1, 3)      # charge date relative to ship date (days)
REFUND_WINDOW = (-2, 5)    # credit date relative to refund date (days)
MAX_COMBO_CANDIDATES = 12
MAX_COMBO_SIZE = 4


def is_amazon_retail(text: str | None) -> bool:
    if not text:
        return False
    upper = text.upper()
    if any(p in upper for p in AMAZON_EXCLUDE_PATTERNS):
        return False
    return any(p in upper for p in AMAZON_RETAIL_PATTERNS)


@dataclass
class Charge:
    kind: Literal["card", "checking"]
    id: int
    date: date
    amount: Decimal  # positive = spend, negative = credit
    last4: str | None


@dataclass
class MatchStats:
    matched_shipments: int
    unmatched_shipments: int
    matched_refunds: int


def amazon_charges(db: Session, user_id: int, start: date, end: date) -> list[Charge]:
    """Amazon retail charges and credits dated in [start, end], card and checking."""
    out: list[Charge] = []
    card_rows = (
        db.query(models.CreditCardTransaction, models.CreditCard.last_four)
        .join(models.CreditCard, models.CreditCard.id == models.CreditCardTransaction.card_id)
        .filter(
            models.CreditCardTransaction.user_id == user_id,
            models.CreditCardTransaction.date >= start,
            models.CreditCardTransaction.date <= end,
        )
        .all()
    )
    for txn, last_four in card_rows:
        if is_amazon_retail(txn.merchant) or is_amazon_retail(txn.description):
            out.append(Charge("card", txn.id, txn.date, Decimal(txn.amount), last_four))
    checking_rows = (
        db.query(models.Transaction)
        .filter(
            models.Transaction.user_id == user_id,
            models.Transaction.is_actual.is_(True),
            models.Transaction.date >= start,
            models.Transaction.date <= end,
        )
        .all()
    )
    for txn in checking_rows:
        if is_amazon_retail(txn.description):
            out.append(Charge("checking", txn.id, txn.date, -Decimal(txn.amount), None))
    return out


@dataclass
class _Shipment:
    member_id: int
    when: date
    total: Decimal
    last4: str | None
    items: list[models.AmazonOrderItem]


def _build_shipments(items: list[models.AmazonOrderItem]) -> list[_Shipment]:
    groups: dict[tuple[int, str, date], _Shipment] = {}
    for it in items:
        when = it.ship_date or it.order_date
        key = (it.member_id, it.order_id, when)
        ship = groups.get(key)
        if ship is None:
            ship = groups[key] = _Shipment(it.member_id, when, Decimal(0), None, [])
        ship.items.append(it)
        ship.total += Decimal(it.item_total)
        if ship.last4 is None:
            ship.last4 = it.payment_last4
    return sorted(groups.values(), key=lambda s: (s.when, s.member_id, s.items[0].order_id))


def _in_window(charge_date: date, anchor: date, window: tuple[int, int]) -> bool:
    return anchor + timedelta(days=window[0]) <= charge_date <= anchor + timedelta(days=window[1])


def _assign(ship: _Shipment, charge: Charge) -> None:
    for it in ship.items:
        it.charge_date = charge.date
        if charge.kind == "card":
            it.matched_card_txn_id = charge.id
        else:
            it.matched_txn_id = charge.id


def rematch(db: Session, user_id: int, member_id: int | None = None) -> MatchStats:
    """Clear and recompute matches for the user (or one member)."""
    item_q = db.query(models.AmazonOrderItem).filter(models.AmazonOrderItem.user_id == user_id)
    refund_q = db.query(models.AmazonRefund).filter(models.AmazonRefund.user_id == user_id)
    all_items = item_q.all()
    all_refunds = refund_q.all()
    items = [i for i in all_items if member_id is None or i.member_id == member_id]
    refunds = [r for r in all_refunds if member_id is None or r.member_id == member_id]

    # Charges already claimed by rows outside this rematch's scope stay claimed.
    used: set[tuple[str, int]] = set()
    for it in all_items:
        if it not in items:
            if it.matched_card_txn_id:
                used.add(("card", it.matched_card_txn_id))
            if it.matched_txn_id:
                used.add(("checking", it.matched_txn_id))
    for r in all_refunds:
        if r not in refunds and r.matched_card_txn_id:
            used.add(("card", r.matched_card_txn_id))

    for it in items:
        it.matched_card_txn_id = None
        it.matched_txn_id = None
        it.charge_date = None
    for r in refunds:
        r.matched_card_txn_id = None

    shipments = _build_shipments(items)
    if not shipments and not refunds:
        db.commit()
        return MatchStats(0, 0, 0)

    anchors = [s.when for s in shipments]
    lo = min(
        [a + timedelta(days=SHIP_WINDOW[0]) for a in anchors]
        + [r.refund_date + timedelta(days=REFUND_WINDOW[0]) for r in refunds]
    )
    hi = max(
        [a + timedelta(days=SHIP_WINDOW[1]) for a in anchors]
        + [r.refund_date + timedelta(days=REFUND_WINDOW[1]) for r in refunds]
    )
    charges = amazon_charges(db, user_id, lo, hi)
    spend = [c for c in charges if c.amount > 0 and (c.kind, c.id) not in used]

    # Pass 1: one shipment <-> one charge.
    matched: set[int] = set()  # indexes into shipments
    for idx, ship in enumerate(shipments):
        cands = [
            c for c in spend
            if (c.kind, c.id) not in used
            and abs(c.amount - ship.total) <= TOLERANCE
            and _in_window(c.date, ship.when, SHIP_WINDOW)
        ]
        if not cands:
            continue
        best = min(
            cands,
            key=lambda c: (
                0 if ship.last4 and c.last4 == ship.last4 else 1,
                abs((c.date - ship.when).days),
                c.id,
            ),
        )
        used.add((best.kind, best.id))
        _assign(ship, best)
        matched.add(idx)

    # Pass 2: one charge covering several same-member shipments.
    for charge in sorted((c for c in spend if (c.kind, c.id) not in used), key=lambda c: (c.date, c.id)):
        for member in sorted({s.member_id for s in shipments}):
            cands = [
                i for i, s in enumerate(shipments)
                if i not in matched and s.member_id == member and _in_window(charge.date, s.when, SHIP_WINDOW)
            ]
            cands.sort(key=lambda i: (abs((charge.date - shipments[i].when).days), i))
            cands = cands[:MAX_COMBO_CANDIDATES]
            hit = None
            for size in range(2, MAX_COMBO_SIZE + 1):
                for combo in combinations(cands, size):
                    if sum((shipments[i].total for i in combo), Decimal(0)) == charge.amount:
                        hit = combo
                        break
                if hit:
                    break
            if hit:
                used.add((charge.kind, charge.id))
                for i in hit:
                    _assign(shipments[i], charge)
                    matched.add(i)
                break

    # Refunds: one credit each, card only (AmazonRefund has no checking link).
    credits = [c for c in charges if c.kind == "card" and c.amount < 0]
    matched_refunds = 0
    for r in sorted(refunds, key=lambda r: (r.refund_date, r.id)):
        cands = [
            c for c in credits
            if (c.kind, c.id) not in used
            and abs(-c.amount - Decimal(r.amount)) <= TOLERANCE
            and _in_window(c.date, r.refund_date, REFUND_WINDOW)
        ]
        if not cands:
            continue
        best = min(cands, key=lambda c: (abs((c.date - r.refund_date).days), c.id))
        used.add((best.kind, best.id))
        r.matched_card_txn_id = best.id
        matched_refunds += 1

    db.commit()
    return MatchStats(len(matched), len(shipments) - len(matched), matched_refunds)
