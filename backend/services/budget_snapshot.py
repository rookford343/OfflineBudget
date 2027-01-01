"""Household budget snapshot -- 'Left to Spend' / 'Safety Margin' and the
supporting credit-card/category/merchant data shown on the Dashboard and in
the weekly email. Formulas reverse-engineered from the user's Budget.xlsx
(sheets "Budget" and "2026 Overview") and verified to reproduce its real
numbers exactly -- see backend/tests/test_budget_snapshot.py.
"""
from __future__ import annotations
import calendar
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING
from typing import NamedTuple
from sqlalchemy.orm import Session
from backend import models
from backend.schemas import BudgetSnapshot, CardSnapshot, WeeklyLow, WeeklyDigestCategory, MerchantSpendingEntry, ExplainChild
from backend.services.explain import ExplainBuilder
from backend.services.low_point_explain import low_point_ladder
from backend.services.card_matching import card_matches_description
from backend.services.forecast_walk import floor_add_backs, floor_balances, floor_mask, locked_payoff_in_balance, standard_walk
from backend.services.cushion import DEFAULT_CUSHION, cushion_for, cushion_status
from backend.services.forecast_engine import (
    ScenarioProposal,
    _card_payoff_date_for_charge, _most_recent_occurrence_on_or_before, _next_occurrence_on_or_after,
)
from backend.services.card_spending import card_month_spending
from backend.services.pending import card_pending, checking_balance_with_pending, checking_pending_rows
from backend.services.card_bill_early_charge import CardBill, EarlyCharge, early_charges
from backend.services.card_payment_model import CardPayment
from backend.services.month_base import build_month_base, card_bill_occurrences
from backend.services.spendable_pacer import compute_weekly_spendable
from backend.services.spending_helpers import category_totals_for_range, merchant_totals
from backend.services.statement_reconcile import statement_stale_reason


class EarlyChargedBill(NamedTuple):
    """A card bill dated after as_of whose real charge is already on its card.
    `charged_on` is the date that charge arrived; `in_balance` is whether the
    card's balance / cycle estimate already holds it (a pending charge always
    does; a posted one only once the balance was refreshed on or after it, or
    when it was entered by hand, which raises the balance directly). `posted`
    is False for a pending charge: it is on no closed statement, so only the
    next cycle estimate (its `carried`) can hold it (v21)."""
    card_id: int
    due: date
    amount: Decimal
    charged_on: date | None = None
    in_balance: bool = True
    posted: bool = True


class LeftoverParts(NamedTuple):
    income: Decimal           # includes ss_boost
    expenses: Decimal
    savings_budget: Decimal
    committed_savings: Decimal
    groceries_budget: Decimal
    leftover: Decimal
    ss_boost: Decimal = Decimal("0")
    one_off_out: Decimal = Decimal("0")
    one_off_in: Decimal = Decimal("0")
    # Outflow one-offs charged to a card and already settled on/before as_of:
    # card spending this month already holds them (see compute_budget_snapshot).
    one_offs_on_card: Decimal = Decimal("0")
    # This month's card-linked bill occurrences (the 'Credit Card Bills'
    # list), read off the same month base at the same amounts Leftover
    # subtracted: all of them, and those dated on/before as_of.
    card_bills_total: Decimal = Decimal("0")
    card_bills_charged: Decimal = Decimal("0")
    # The part of card_bills_charged that is early-charged (dated after as_of,
    # real charge already on the card), itemised so Safety Margin can decide
    # per bill whether the walk's low already holds it. Left to Spend takes
    # card_bills_charged whole: card spending holds the real charge there.
    early_charged_bills: tuple[EarlyChargedBill, ...] = ()


def leftover_parts(
    db: Session, user: models.User, as_of: date,
    extra_items: list[models.RecurringItem] | None = None,
) -> LeftoverParts:
    """The pieces of `leftover` for as_of's month, from the same
    build_month_base the Recurring page's month summary reads -- so the
    Dashboard's Leftover equals the Recurring strip's Left over to the cent
    (the user's decision, 2026-11: same income, same bill amounts, Groceries
    and Savings shown on both). See month_base for the counting rules.

    History: until 2026-11 this counted monthly-frequency income only, each
    bill at its base item.amount (ignoring a real statement amount entered
    for this month), quarterly bills spread as 1/3 a month (Budget!B15's
    Stormwater accrual), weekly/biweekly bills not at all, no planned
    one-offs, and no Social Security boost -- so it never matched the
    Recurring page's Left over."""
    base = build_month_base(db, user, as_of.year, as_of.month, extra_items)
    on_card = sum(
        (o.amount for o in base.one_offs
         if o.card_id is not None and o.settled and o.date <= as_of
         and o.direction == models.PlannedDirection.outflow),
        Decimal("0"),
    )
    card_bills = card_bill_occurrences(base)
    # A bill whose real charge already showed up on its card before the bill's
    # date (pending or posted) is charged now, not on its date: card spending
    # and the card's pending already hold the real charge (v18; see
    # services/card_bill_early_charge.py).
    early_charge_by_bill = early_charges(
        db, user.id,
        [CardBill(o.recurring_item_id, o.card_id, o.name, o.date, o.amount) for o in card_bills],
        as_of,
    )
    early_charged = set(early_charge_by_bill)
    # When each card's balance was last refreshed: a posted early charge dated
    # after that is not in the card's balance yet (v21).
    refreshed = dict(
        db.query(models.CreditCard.id, models.CreditCard.balance_as_of).filter(
            models.CreditCard.user_id == user.id,
            models.CreditCard.id.in_({o.card_id for o in card_bills}),
        ).all()
    ) if early_charged else {}

    def _in_balance(card_id: int, charge: EarlyCharge) -> bool:
        stamp = refreshed.get(card_id)
        # No stamp = no freshness signal: trust the balance, as everywhere else.
        return (not charge.posted) or charge.manual or stamp is None or charge.on <= stamp.date()
    # The total also holds a scenario's proposed card bills: the safety walk
    # leaves every card bill still to charge this month out of the card
    # payment, so this total is the only place a proposal's bill is
    # subtracted. They are not in posted card spending, so not in `charged`.
    card_bills_total = sum((o.amount for o in card_bill_occurrences(base, include_proposed=True)), Decimal("0"))
    return LeftoverParts(
        card_bills_total=card_bills_total,
        card_bills_charged=sum(
            (o.amount for o in card_bills
             if o.date <= as_of or (o.recurring_item_id, o.date) in early_charged),
            Decimal("0"),
        ),
        early_charged_bills=tuple(
            EarlyChargedBill(
                o.card_id, o.date, o.amount, charge.on, _in_balance(o.card_id, charge), charge.posted,
            )
            for o in card_bills
            if (charge := early_charge_by_bill.get((o.recurring_item_id, o.date))) is not None
        ),
        income=base.income_total, expenses=base.expense_total,
        savings_budget=base.savings_budget, committed_savings=base.committed_savings,
        groceries_budget=base.groceries_budget, leftover=base.left_over,
        ss_boost=base.ss_boost_total,
        one_off_out=base.one_off_out_total, one_off_in=base.one_off_in_total,
        one_offs_on_card=on_card,
    )


def _unheld_early_charge(
    early_bills: tuple[EarlyChargedBill, ...], active_cards: list, days: list,
    as_of: date, low_date: date | None,
) -> Decimal:
    """The early-charged card bills the Safety walk's low does NOT yet hold.

    An early-charged bill's real charge sits on its card, and the Safety walk
    pays it with that card's payoff. Which payoff depends on when the charge
    arrived (v21): a charge before a statement's close is on that statement,
    so the payoff is `_card_payoff_date_for_charge(charge date)`; a PENDING
    charge is never on a closed statement (it sits in `card_pending`, which
    feeds the cycle estimate's `carried`), so it skips this step. When the
    walk has a locked payoff for the card on that date it is the holder, even
    though `floor_balances` adds locked payoffs back inside their dip (the
    closed statement's amount includes the charge). Otherwise the holder is the
    card's cycle-estimate payment (the charge is in its `carried`), or, for a
    card with no estimate, the subscription-fallback payoff for the bill's
    date. A low dated before the holder does not contain the money, so the
    bill stays subtracted; on or after it, the bill is added back as charged.
    A LOCKED holder is the exception inside its own dip (its payoff day through
    the next income day): the floor adds that payment back, so a low there
    does not contain the money either and the bill stays subtracted (v22).

    Lines are matched on `ForecastTransaction.card_id`, never the label, so
    cards that share a name stay separate. A bill with no line (suppressed,
    never projected, or beyond the lookahead) holds nothing: it stays
    subtracted, the conservative reading. A bill whose posted charge is dated
    after the card's last balance refresh (`in_balance` False) is not in the
    card's balance or its cycle estimate, so it stays subtracted too, unless
    the card has no estimate and the fallback payoff carries the bill itself.
    With no low date there is nothing to compare: the add-back stays whole.

    Left to Spend's add-back is a different metric and is NOT changed: card
    spending already holds the real charge there."""
    if low_date is None or not early_bills:
        return Decimal("0")
    cycle_due: dict[int, date] = {}
    locked_dues: set[tuple[int, date]] = set()
    flat_dues: set[tuple[int, date]] = set()
    for day in days:
        if day.date < as_of:
            continue
        for t in day.transactions:
            if t.card_id is None or not t.is_cc_payment:
                continue
            basis = t.basis or {}
            if basis.get("kind") == "cycle_estimate" and basis.get("statement_date") is not None:
                cycle_due.setdefault(t.card_id, day.date)
            elif basis.get("kind") == "locked":
                locked_dues.add((t.card_id, day.date))
            elif basis.get("kind") == "subscription_flat":
                flat_dues.add((t.card_id, day.date))
    cards_by_id = {c.id: c for c in active_cards}
    unheld = Decimal("0")
    for bill in early_bills:
        card = cards_by_id.get(bill.card_id)
        holding: date | None = None
        holder_locked = False
        carries_bill_itself = False
        if card is not None and bill.charged_on is not None and bill.posted:
            closed_statement_due = _card_payoff_date_for_charge(card, bill.charged_on)
            if (bill.card_id, closed_statement_due) in locked_dues:
                holding, holder_locked = closed_statement_due, True
        if holding is None:
            holding = cycle_due.get(bill.card_id)
        if holding is None and card is not None:
            fallback = _card_payoff_date_for_charge(card, bill.due)
            if (bill.card_id, fallback) in flat_dues:
                holding, carries_bill_itself = fallback, True
        # A locked holder is added back on the days of its dip (`floor_balances`),
        # so a low inside that dip does not contain the charge either.
        in_dip_of_holder = holder_locked and not locked_payoff_in_balance(days, holding, low_date)
        if (
            holding is None or low_date < holding or in_dip_of_holder
            or not (bill.in_balance or carries_bill_itself)
        ):
            unheld += bill.amount
    return unheld


def leftover_children(parts: LeftoverParts) -> list[ExplainChild]:
    """The pieces of `leftover`, signed so they sum to it exactly. Notes
    carry no figures: the frontend renders notes unmasked."""
    children = [
        ExplainChild(label="Income this month", amount=parts.income - parts.ss_boost,
                     note="Every paycheck and other income landing this month"),
    ]
    if parts.ss_boost:
        children.append(ExplainChild(
            label="Social Security max", amount=parts.ss_boost,
            note="Wage base met, so paychecks no longer have Social Security withheld",
        ))
    children.append(ExplainChild(
        label="Recurring bills this month", amount=-parts.expenses,
        note="Every bill charged this month at this month's amount (a real statement amount "
             "when you've entered one); quarterly and yearly bills in the month they're due",
    ))
    if parts.one_off_out or parts.one_off_in:
        children.append(ExplainChild(
            label="Planned one-offs this month", amount=parts.one_off_in - parts.one_off_out,
            note="One-off purchases and inflows landing this month, as on the Recurring page",
        ))
    children += [
        ExplainChild(label="Savings set aside", amount=-parts.committed_savings),
        ExplainChild(label="Groceries budget", amount=-parts.groceries_budget),
    ]
    return children


class LookaheadWindow(NamedTuple):
    """The forecast walk + floor balances built once for the rolling lookahead,
    plus the 3-month floor read off it. Carrying `days`/`floor` alongside the
    floor lets a second caller (the email's next-month low) slice the SAME
    walk instead of re-running build_forecast -- next month always sits
    inside this window, so there is never a reason to ask forecast_engine
    twice for the same stretch of days."""
    minimum: Decimal
    minimum_date: date | None
    days: list
    # Always all-True since the floor stopped masking whole days (v22); kept
    # because `_weekly_lows` still reads it (and tests build windows with it).
    mask: list[bool]
    # floor_mask over the same days, kept even when `mask` is all-True (the
    # display walk): False inside a locked statement-payment dip. Only used to
    # name the cause of a displayed low.
    locked_mask: tuple[bool, ...] = ()
    # Per day: the card whose locked payoff started the dip that day sits in,
    # None outside a dip (or when no card name is recoverable).
    dip_cards: tuple[str | None, ...] = ()
    # Per day: the balance that may be the reported floor. The Safety walk's is
    # `floor_balances` (a locked card payment added back inside its dip); the
    # display walk's is the true projected balance. Every floor read goes
    # through these, not `days[i].projected_balance`.
    floor: tuple[Decimal, ...] = ()
    # Per day: the (card, amount) locked payments added back to reach that
    # day's `floor` candidate (empty on the display walk and outside a dip).
    # `days[i].projected_balance + sum(add_backs[i]) == floor[i]`.
    add_backs: tuple[tuple[tuple[str, Decimal], ...], ...] = ()


def _dip_cards(days: list, active_cards: list) -> list[str | None]:
    """Per forecast day: the name of the card whose payoff started the locked
    dip the day sits in (the same dip rule as floor_mask), else None."""
    def _payoff_card(day) -> str | None:
        for t in day.transactions:
            if t.is_cc_locked:
                name = (t.name or "").strip()
                if name.startswith("CC Payment:"):
                    return name.split(":", 1)[1].strip() or None
                for card in active_cards:
                    if card_matches_description(card, name):
                        return card.name
                return name or None
        for t in day.transactions:
            if t.is_actual and t.amount < 0:
                for card in active_cards:
                    if card_matches_description(card, t.name):
                        return card.name
        return None

    out: list[str | None] = []
    current: str | None = None
    in_dip = False
    for day in days:
        is_payoff = any(t.is_cc_locked for t in day.transactions) or any(
            t.is_actual and t.amount < 0
            and any(card_matches_description(c, t.name) for c in active_cards)
            for t in day.transactions
        )
        if is_payoff:
            # The LATEST locked payoff at or before this day names the card.
            current = _payoff_card(day)
        if is_payoff:
            in_dip = True
        if any(t.type == "income" and t.amount > 0 for t in day.transactions):
            in_dip = False
        out.append(current if in_dip else None)
    return out


def _cause_note(window: "LookaheadWindow", day_date: date | None) -> str | None:
    """`after the {card} statement payment` when `day_date` falls inside a
    locked dip, else None. Never carries an amount."""
    if day_date is None:
        return None
    for day, ok, card in zip(window.days, window.locked_mask, window.dip_cards):
        if day.date == day_date and not ok and card:
            return f"after the {card} statement payment"
    return None


def _months_ahead_end(as_of: date, months: int) -> date:
    """as_of plus `months` calendar months, clamped to a real day if the
    target month is shorter (e.g. Jan 31 + 1 month -> Feb 28/29)."""
    end_month = as_of.month + months
    end_year = as_of.year + (end_month - 1) // 12
    end_month = (end_month - 1) % 12 + 1
    return date(end_year, end_month, min(as_of.day, calendar.monthrange(end_year, end_month)[1]))


def _floor_minimum(
    days: list, balances: list[Decimal], as_of: date,
    *, start: date | None = None, end: date | None = None,
) -> tuple[Decimal, date | None]:
    """Lowest of `balances` (one per day in `days`) among the days on/after
    `as_of` (and inside [start, end] if given), with that day's date; no
    answer at all if the range has no forecast days. `balances` is
    `floor_balances` for the Safety floor and the projected balances for a
    displayed low. The amount returned is the balance on that list, so on the
    Safety floor it is the candidate balance, not `projected_balance`. Ties go
    to the earliest day."""
    def _in_range(d: date) -> bool:
        if d < as_of:
            return False
        if start is not None and d < start:
            return False
        if end is not None and d > end:
            return False
        return True

    candidates = [(b, day.date) for day, b in zip(days, balances) if _in_range(day.date)]
    if not candidates:
        return Decimal("0"), None
    return min(candidates, key=lambda c: c[0])


def _weekly_status(amount: Decimal, note: str | None, cushion: Decimal) -> str:
    """A low inside a locked statement-payment dip (it has a cause note) never
    raises the cushion alarm (owner, 2026-11-29: "Show it, no alarm"); only
    below $0 is it "danger". Any other low uses the cushion rule."""
    if note is not None:
        return "danger" if amount < 0 else "ok"
    return cushion_status(amount, cushion)


def _weekly_lows(window: LookaheadWindow, as_of: date, cushion: Decimal) -> list[WeeklyLow]:
    """Lowest unmasked balance per rolling 7-day bucket starting at `as_of`.
    On the display walk nothing is masked (since 2026-11-29), so a bucket
    holding a locked statement-payment dip reports the dip, with a cause note.
    The last bucket ends on the window's last day and may be shorter. A bucket
    with no unmasked day is a gap (amount/date None), never $0. Ties go to the
    earliest day."""
    live = [d for d in window.days if d.date >= as_of]
    if not live:
        return []
    unmasked = {id(d) for d, ok in zip(window.days, window.mask) if ok}
    last = max(d.date for d in live)
    out: list[WeeklyLow] = []
    start = as_of
    while start <= last:
        end = min(start + timedelta(days=6), last)
        cands = [d for d in live if start <= d.date <= end and id(d) in unmasked]
        if cands:
            low = min(cands, key=lambda d: (d.projected_balance, d.date))
            note = _cause_note(window, low.date)
            out.append(WeeklyLow(
                start=start, end=end, amount=low.projected_balance, date=low.date,
                status=_weekly_status(low.projected_balance, note, cushion),
                note=note,
            ))
        else:
            out.append(WeeklyLow(start=start, end=end))
        start = end + timedelta(days=1)
    return out


def _lookahead_window(
    db: Session, user_id: int, account_id: int, as_of: date, months: int = 3,
    *, proposal: ScenarioProposal | None = None,
    overrides: list[dict] | None = None,
    include_unbilled_card_bills: bool = False,
) -> LookaheadWindow:
    """The lowest projected checking balance over the NEXT `months` months and
    the day it lands. The Safety walk hides only the LOCKED-IN card payment
    inside its dip (`floor_balances`); the display walk reports the true low,
    dip included.

    Since 2026-11-29 ("Show true low, label it") the display walk
    (`include_unbilled_card_bills=True`) no longer masks the locked dip, so the
    displayed lows match the Forecast tab. `locked_mask`/`dip_cards` on its
    window only drive the "after the {card} statement payment" cause note.
    Only the Safety walk still adds the locked payment back; everything below about the floor rule
    (2026-08-14) describes that walk.

    `include_unbilled_card_bills` picks the walk. False (the default) is
    Safety Margin's walk: this month's not-yet-charged card subscriptions
    stay out of the next card payment, because Safety Margin subtracts them
    itself. True is the Forecast tab's walk, which the DISPLAYED lowest
    points read (approved 2026-11-06), so "Lowest next month" and "Lowest in
    the next 3 months" show the same balances the Forecast tab draws.

    `overrides` is a scenario's amount tweaks on EXISTING recurring items, in
    `build_forecast`'s shape ({"recurring_item_id", "amount_delta"}). It is
    keyword-only with a None default because the Dashboard and the daily email
    call this with no scenario at all and must keep behaving identically. A
    scenario holding only tweaks and no proposals used to arrive here with the
    tweaks dropped on the floor, so the impact strip reported "no change" about
    a change the chart beside it was already drawing.

    The distinction is locked vs in-flux, not payoff vs everything else (the user,
    2026-08-14). The next payoff has already been statemented: its amount is
    known and its date is fixed, so "8/25 is locked in and typically does not
    change unless a refund happens". It cannot be the answer to "how much more
    can I spend", because no amount of restraint changes it. Every LATER
    payoff is a forecast, still in flux and still responsive to what the user
    spends, so those stay in the running and can absolutely be the floor.

    Skipping only the locked payoff DAY is not enough and was tried first: the
    balance sits flat at the post-payoff figure until the next inflow, so the
    minimum simply moved to 8/26 and nothing changed. The locked payment has to
    stay out through to the next income event.

    Since v22 it is the locked PAYMENT that stays out, not the whole day.
    Hiding the day also hid anything else that landed on it: two cards due the
    same day, one already locked and the other still an estimate, lost the
    estimate from the floor and the margin jumped by it until that statement
    closed. Now, from a locked payoff through to the next income day, a day's
    floor candidate is its projected balance plus the locked payoff amounts
    that started or joined the dip (`floor_balances`). Another card's estimate
    on the same day, and ordinary bills, still count. The reported amount is
    that candidate balance and the date is the day it is lowest.

    A first pass on 2026-08-14 excluded EVERY payoff dip this way and put the
    floor on 8/31 at $5,500.00, which was too generous: it also excluded the
    9/25 estimated payoff, the very event the user needs to see. His sheet includes
    it -- '2026 Forecast'!L36 is the 9/25 payment at $3,200.00, sitting inside
    the B25 range.

    The locked payoff still shows up in the balance walk; it is only added
    back when reading the floor.

    Rolling window, not the calendar quarter (the user, 2026-08-14: "the lowest
    point in the next 3 months"). The calendar quarter shrank as the quarter
    aged -- asked on 8/14 it looked only as far as 9/30, six and a half weeks,
    and on 9/28 it would have looked two days ahead and called that a floor.
    A large purchase in September has to answer for October and November too.

    The date is returned as well as the amount because it is the more
    actionable half: the user's spreadsheet keeps both side by side
    ('2026 Overview'!B23:C27) and reads them together before approving a large
    purchase. A trough of $500 next week means something very different from
    the same trough in ten weeks.

    History worth keeping, because this function has now been wrong in both
    directions. A version before 2026-08-09 excluded the payoff from the walk
    ENTIRELY, on the theory that subtracting the card balance downstream
    double-counted it; that was wrong, and the real double-count was
    downstream using the full balance instead of new-spending-since-statement.
    The fix then swung to letting the payoff set the floor, which is what the user
    corrected on 2026-08-14. The distinction that reconciles both: the payoff
    belongs in the BALANCE (it is real money leaving), and does not belong in
    the FLOOR (it is not a constraint on future spending). Safety Margin still
    subtracts only the recurring card bills not yet charged this month, never
    the statemented balance again.
    """
    end = _months_ahead_end(as_of, months)

    # Started early so the skip state below is already settled by `as_of` --
    # asking on the 27th, three days into a payoff dip, must give the same
    # answer as asking on the 14th.
    days = standard_walk(
        db, user_id, account_id, as_of, end,
        # Safety Margin subtracts this month's card bills itself, so its
        # walk ("safety") must not also fold them into the carried cycle's
        # payoff. The displayed lows read "display", like the Forecast tab.
        purpose="display" if include_unbilled_card_bills else "safety",
        overrides=overrides, proposal=proposal,
    )
    if not days:
        return LookaheadWindow(Decimal("0"), None, [], [], (), (), ())

    # A payoff dip is only recognizable via `is_cc_locked` while it's still a
    # PROJECTED line. Once it becomes a real actual transaction -- recorded
    # via Record Payment, or bank-synced in -- that flag is never set (real
    # actuals don't carry it), so the dip silently started counting as the
    # floor again the moment the payoff actually happened. the user's real Chase
    # payoff, 2026-08-27: a real `Transaction` dated today, description
    # "CC Payment: Chase Sapphire", $7,500.00 -- is_cc_locked=False, floor
    # landed on it anyway. Recognize a real payoff the same way
    # `_cc_actual_nearby` already does elsewhere in this codebase: match the
    # card by name/last-four against the transaction's description, not by a
    # flag that only exists on projections.
    active_cards = db.query(models.CreditCard).filter(
        models.CreditCard.user_id == user_id,
        models.CreditCard.is_active == True,
    ).all()

    locked_mask = floor_mask(days, active_cards)
    # The displayed lows (the display walk) show the true low, locked payoff
    # dip included (owner, 2026-11-29: "Show true low, label it"). Only the
    # Safety walk still bars the locked dip from being the floor.
    # Safety walk: each day's floor candidate is its balance with the locked
    # card payments of the current dip added back (`floor_balances`), so a
    # locked payment is the only thing hidden, never the whole day.
    mask = [True] * len(days)
    floor = (
        [day.projected_balance for day in days] if include_unbilled_card_bills
        else floor_balances(days, active_cards)
    )
    minimum, minimum_date = _floor_minimum(days, floor, as_of)
    add_backs = () if include_unbilled_card_bills else tuple(
        tuple(lines) for lines in floor_add_backs(days, active_cards)
    )
    return LookaheadWindow(
        minimum, minimum_date, days, mask, tuple(locked_mask),
        tuple(_dip_cards(days, active_cards)), tuple(floor), add_backs,
    )


def _lookahead_minimum(
    db: Session, user_id: int, account_id: int, as_of: date, months: int = 3,
    *, proposal: ScenarioProposal | None = None,
    overrides: list[dict] | None = None,
) -> tuple[Decimal, date | None]:
    """Thin wrapper kept for `_lookahead_window`'s existing direct
    callers/tests, which depend on this exact (amount, date) 2-tuple contract
    rather than the full window. See `_lookahead_window` for the real logic
    and its history."""
    window = _lookahead_window(
        db, user_id, account_id, as_of, months, proposal=proposal, overrides=overrides,
    )
    return window.minimum, window.minimum_date


def _next_calendar_month_bounds(as_of: date) -> tuple[date, date, str]:
    """The calendar month after as_of's own month -- November for an October
    as_of, January of the FOLLOWING year for a December as_of."""
    year = as_of.year + (1 if as_of.month == 12 else 0)
    month = 1 if as_of.month == 12 else as_of.month + 1
    start = date(year, month, 1)
    end = date(year, month, calendar.monthrange(year, month)[1])
    return start, end, start.strftime("%B")


class SafetyCycle(NamedTuple):
    """The card statement cycle Safety Margin looks through: the card, the date
    its open statement closes, and the date that statement is paid."""
    card_name: str
    close_date: date
    payoff_date: date


def _safety_cycle(active_cards, as_of: date) -> "SafetyCycle | None":
    """The cycle whose payment ends the Safety Margin window (owner, 2026-11-30).

    For each card with a statement_day and due_day: the close is the first
    statement day strictly AFTER as_of (a charge MADE today lands on the next
    statement when today is a statement day; this describes where a new charge
    lands, not a posted row, since a posted row dated on the close day belongs
    to the closing statement), the payoff is when a charge made tomorrow leaves checking, so
    close and payoff stay paired. The anchor is the LATEST payoff; ties go to the earliest
    close, then the card name. None when no card qualifies."""
    tomorrow = as_of + timedelta(days=1)
    cycles = [
        SafetyCycle(
            card.name,
            _next_occurrence_on_or_after(card.statement_day, tomorrow),
            _card_payoff_date_for_charge(card, tomorrow),
        )
        for card in active_cards
        if card.statement_day and card.due_day
    ]
    if not cycles:
        return None
    return min(cycles, key=lambda c: (-c.payoff_date.toordinal(), c.close_date, c.card_name))


def _next_month_minimum(
    window: LookaheadWindow, as_of: date,
) -> tuple[Decimal, date | None, date, str]:
    """The lowest projected checking balance within the calendar month after
    as_of, read from the SAME days/mask `_lookahead_window` already built --
    next month always sits inside the rolling 3-month window, so this never
    triggers a second build_forecast call. Read off the display walk, which is
    unmasked (since 2026-11-29), so a locked statement-payment dip in next
    month IS the reported low; only Safety Margin's walk still masks it.

    Returns (minimum, minimum_date, month_start, month_label); month_start
    (the 1st of next month) is always present, even with no forecast data to
    report a minimum for, since the email's "move money in by" line needs it
    independent of where any particular low lands.
    """
    start, end, label = _next_calendar_month_bounds(as_of)
    if not window.days:
        return Decimal("0"), None, start, label
    minimum, minimum_date = _floor_minimum(window.days, window.floor, as_of, start=start, end=end)
    return minimum, minimum_date, start, label


def _round_up_to_thousand(amount: Decimal) -> Decimal:
    """`amount` (always non-negative here) rounded UP to the next whole
    $1,000 -- 612.40 -> 1000, 1000.00 -> 1000 (already a multiple, so no
    bump), 1000.01 -> 2000. Used for "Move $Y into checking" -- Y is sized
    in whole thousands, not to the cent, because that is how the user
    actually moves money between accounts.

    Moved here from summary_generator.py (2026-11-15) so the email and the
    Dashboard compute `move_to_checking_needed` once, in one place --
    summary_generator re-exports this name so
    `from backend.services.summary_generator import _round_up_to_thousand`
    keeps working for its existing test.
    """
    return (amount / Decimal("1000")).to_integral_value(rounding=ROUND_CEILING) * Decimal("1000")


DEFAULT_SAFETY_CUSHION = DEFAULT_CUSHION


def lookahead_status(minimum: Decimal, cushion: Decimal) -> str:
    """How the 3-month low reads against the one cushion; see
    services/cushion.py cushion_status."""
    return cushion_status(minimum, cushion)


def _weekly_allowance(amount: Decimal, as_of: date) -> tuple[Decimal, int]:
    last_day = calendar.monthrange(as_of.year, as_of.month)[1]
    days_remaining = last_day - as_of.day + 1
    if days_remaining <= 7:
        weekly = amount
    else:
        weekly = (amount / (Decimal(days_remaining) / Decimal(7))).quantize(Decimal("0.01"))
    return weekly, days_remaining


class SpendingBreakdown(NamedTuple):
    total: Decimal
    categories: list[WeeklyDigestCategory]
    top_merchants: list[MerchantSpendingEntry]


def spending_breakdown(db: Session, user_id: int, start: date, end: date, *, merchant_limit: int = 10) -> SpendingBreakdown:
    """Spending in [start, end]: the total, per-category totals (highest
    first) and top merchants. The one definition behind the Dashboard's
    weekly digest and the email's weekly and monthly sections."""
    cat_totals = category_totals_for_range(db, user_id, start, end)
    cat_map = {c.id: c.name for c in db.query(models.Category).filter(models.Category.user_id == user_id).all()}
    categories = sorted(
        (
            WeeklyDigestCategory(
                category_id=cid if cid is not None else 0,
                category_name=cat_map.get(cid, "Unknown") if cid is not None else "Uncategorized",
                total=total,
            )
            for cid, total in cat_totals.items()
        ),
        key=lambda c: c.total,
        reverse=True,
    )
    merchants = merchant_totals(db, user_id, start, end, limit=merchant_limit)
    return SpendingBreakdown(
        total=sum(cat_totals.values(), Decimal("0")),
        categories=categories,
        top_merchants=[MerchantSpendingEntry(name=n, total=t, count=c) for n, t, c in merchants],
    )


def _money(amount: Decimal) -> str:
    """"$1,234.56" -- every figure embedded in a card-payment basis note is
    already non-negative by construction (a clamped carried balance, a sum
    of positive item amounts, an abs()'d one-off, a positive manual/
    subscription estimate), so this never needs the email's "-$" handling."""
    return f"${amount:,.2f}"


def _cc_basis_note(payment: CardPayment | dict | None) -> str | None:
    """The receipt behind one CC Payment/CC Estimate line, from the card-payment
    model's `CardPayment.basis` -- the same dict build_forecast copies onto the
    line's ForecastTransaction (see schemas.ForecastTransaction.basis for the
    shape), so the explain panel passes either the payment or that dict. Unlike the card_children
    notes above, these deliberately DO carry figures: the user asked to see
    exactly what a cycle estimate is built from (2026-10-29), because that's
    the number that jumped when his Chase statement closed."""
    basis = payment.basis if isinstance(payment, CardPayment) else payment
    if not basis:
        return None
    kind = basis.get("kind")
    if kind == "locked":
        due = basis.get("due_date")
        return f"Statement balance, due {due:%b %-d}." if due else "Statement balance."
    if kind == "flat":
        return f"Your usual monthly card spending ({_money(basis.get('monthly_amount', Decimal('0')))})."
    if kind == "subscription_flat":
        return f"Your usual card subscriptions ({_money(basis.get('monthly_amount', Decimal('0')))})."
    if kind == "cycle_estimate":
        pending = basis.get("pending", Decimal("0"))
        spent_since = basis.get("spent_since_statement", Decimal("0"))
        statement_date = basis.get("statement_date")
        subs = basis.get("subscriptions_before_close", Decimal("0"))
        one_offs = basis.get("one_offs", Decimal("0"))
        close_date = basis.get("close_date")
        # Two different stories, kept apart rather than both folded into
        # "pending": live pending_charges (known, not yet posted) versus
        # spending that already posted to the card since its last statement
        # closed but was never itself "pending" (the user's real Apple Card,
        # 2026-10-30 -- $0 pending, $145.30 carried; calling that "pending"
        # was wrong).
        parts = []
        if pending:
            parts.append(f"pending now {_money(pending)}")
        if spent_since:
            stmt_label = f"the {statement_date:%b %-d} statement" if statement_date else "the last statement"
            parts.append(f"spent since {stmt_label} {_money(spent_since)}")
        if subs:
            close_label = f"the {close_date:%b %-d} close" if close_date else "the close"
            parts.append(f"subscriptions billing before {close_label} {_money(subs)}")
        if one_offs:
            parts.append(f"planned one-offs {_money(one_offs)}")
        if not parts:
            parts.append(f"pending now {_money(pending)}")
        note = " + ".join(parts) + ". This is spending so far; it grows as you spend."
        return note[:1].upper() + note[1:]
    return None


def _cc_line_children(days: list, start: date, end: date | None) -> list[ExplainChild]:
    """Every "CC Payment: <card>" / "CC Estimate: <card>" forecast line
    between `start` and `end` inclusive -- the card payments standing behind
    a lowest-point figure, each with the note built from its own basis.
    `days` is the SAME walk `_lookahead_window` already built (passed in by
    the caller), never a second build_forecast call. Named forecast lines
    only -- a card-routed one-off planned expense ("<name> (via <card>)")
    has its own name and is deliberately excluded, matching the user's ask
    for "every card payment line ('CC Payment' / 'CC Estimate')" specifically."""
    if end is None:
        return []
    out: list[ExplainChild] = []
    for day in days:
        if day.date < start or day.date > end:
            continue
        for t in day.transactions:
            if not (t.name.startswith("CC Payment: ") or t.name.startswith("CC Estimate: ")):
                continue
            out.append(ExplainChild(
                label=f"{day.date:%b %-d} — {t.name}", amount=t.amount,
                note=_cc_basis_note(t.basis),
            ))
    return out


def _recent_close_children(active_cards: list, as_of: date) -> list[ExplainChild]:
    """One line per active card whose statement closed in the last 7 days
    (inclusive, never a close still in the future) -- names the moment a
    cycle estimate jumps into a locked payoff, which is exactly what the
    user asked the lowest-point panel to explain (2026-10-29: "the figure
    jumped when the statement closed")."""
    out: list[ExplainChild] = []
    for card in active_cards:
        if not card.statement_day:
            continue
        close = _most_recent_occurrence_on_or_before(card.statement_day, as_of)
        age = (as_of - close).days
        if not (0 <= age <= 7):
            continue
        due = card.next_payment_date or _next_occurrence_on_or_after(card.due_day, close + timedelta(days=1))
        out.append(ExplainChild(
            label=(
                f"{card.name}'s statement closed {close:%b %-d}: its {_money(card.balance_due or Decimal('0'))} "
                f"balance is now the locked {due:%b %-d} payment, and the next payment starts again from "
                "spending so far."
            ),
            amount=Decimal("0"),
        ))
    return out


def compute_budget_snapshot(
    db: Session,
    user: models.User,
    account_id: int,
    as_of: date | None = None,
    *,
    proposal: ScenarioProposal | None = None,
    overrides: list[dict] | None = None,
) -> BudgetSnapshot:
    """`overrides` (a scenario's amount tweaks on existing recurring items)
    reaches the day-by-day walk only -- `_lookahead_minimum`, and therefore
    `lookahead_minimum`, `lookahead_minimum_date`, `safety_margin` and
    `safety_margin_weekly`. It deliberately does NOT reach the flat monthly
    aggregates (`leftover_parts`, hence `leftover` and
    `left_to_spend`); those are not figures the scenario impact strip shows,
    and widening the blast radius would change what the Dashboard means.

    Both scenario kwargs are keyword-only with None defaults so the three
    existing callers -- routers/spending.py's /snapshot, and
    summary_generator's daily and weekly emails -- keep behaving byte for byte
    as they did.
    """
    as_of = as_of or date.today()
    extra_items = list(proposal.items) if proposal else None

    # Groceries is committed, not spendable. the user's sheet formula cancels its
    # groceries term (F5) on both sides -- it is added into the pool and then
    # removed again in the same expression -- so it never reaches Left to
    # Spend. Confirmed 2026-08-16 by the $700.00 swing between his two formula
    # versions: with F5 surviving the sheet read 300.00, with F5 cancelling it
    # reads -400.00, and -400.00 is the number he wants.
    # Under "pull_from_savings" the monthly transfer is not a commitment -- the
    # year is funded by a bonus, not by saving out of each paycheck -- so that
    # money stays spendable and Left to Spend reads higher by the savings
    # budget. Under "save_monthly" it leaves the pool, which is the default and
    # what reconciles to the user's sheet at -400.00.
    parts = leftover_parts(db, user, as_of, extra_items)
    savings_budget = parts.savings_budget
    leftover = parts.leftover

    active_cards = db.query(models.CreditCard).filter(
        models.CreditCard.user_id == user.id,
        models.CreditCard.is_active == True,
    ).all()
    # Card spending counts by CALENDAR MONTH: posted card purchases dated
    # from the 1st through as_of (returns subtract, card payments excluded),
    # plus each card's pending_charges (current, not yet posted).
    # charged_so_far adds back the recurring card bills already charged this
    # month, because leftover already holds them as bills -- so a posted
    # subscription nets out once, as its bill.
    #
    # History: from 2026-08-09 this term was "new spending since each card's
    # last statement" (current_balance - balance_due + pending_charges, the
    # user's spreadsheet cell), which replaced subtracting the full
    # current_balance (that double-counted balance_due). Changed to calendar
    # month on 2026-10-30 at the user's request: when a statement closed late
    # in the month (Chase closes on the 28th), that month's purchases moved
    # into balance_due and stopped counting, so Spendable jumped up before
    # the month was over. Accepted trade-offs: this no longer matches the
    # spreadsheet formula, and transactions count on their posted date, so a
    # late-month charge that posts on the 1st lands in the next month.
    #
    # Per-card fallback: a card whose feed sends no transactions (see
    # card_spending.transaction_fed_card_ids) keeps the old balance-based figure,
    # current_balance - balance_due + pending_charges. Its pending is already
    # inside that figure, so it is left out of the separate pending term.
    month_start = as_of.replace(day=1)
    spending = card_month_spending(db, user.id, active_cards, as_of)
    card_spending_this_month = sum(spending.by_card.values(), Decimal("0"))
    pending_charges_total = spending.pending_outside
    fed_ids = spending.fed_ids
    fed_cards = [c for c in active_cards if c.id in fed_ids]
    # Computed once per card, with real wall-clock "today" (not `as_of`,
    # which can be a past date a scenario or the weekly email is replaying)
    # -- matches CreditCardOut.statement_stale_reason exactly for the
    # CardSnapshot list below.
    # Active cards carrying fresh pending right now: the count and total the
    # phone hero shows. Same accessor and freshness rule as the forecast.
    pending_by_card = [card_pending(c, as_of) for c in active_cards]
    pending_cards = [p for p in pending_by_card if p > 0]
    pending_cards_count = len(pending_cards)
    pending_cards_total = sum(pending_cards, Decimal("0"))
    stale_today = date.today()
    card_stale_reasons = {c.id: statement_stale_reason(c, stale_today) for c in active_cards}
    # The 'Credit Card Bills' list: this month's card-linked bill
    # occurrences (cc_budget_total) and those already charged by as_of
    # (charged_so_far, matching Budget.xlsx's SUMIF(...'<=' & DAY(...))).
    charged_so_far = parts.card_bills_charged
    cc_budget_total = parts.card_bills_total

    # Leftover subtracts this month's planned one-offs (as the Recurring page
    # does). One charged to a card and already settled is inside card
    # spending too, so it is added back once -- the same netting
    # charged_so_far does for card subscriptions.
    one_offs_on_card = parts.one_offs_on_card
    left_to_spend = (
        leftover - card_spending_this_month - pending_charges_total + charged_so_far + one_offs_on_card
    )
    # Two walks, same window/start rules (approved 2026-11-06).
    # `lookahead_window` leaves this month's not-yet-charged card bills out
    # of the next card payment; Safety Margin reads it and subtracts those
    # bills itself. `display_window` keeps them in, exactly as the Forecast
    # tab does, and is what the displayed lows read: lookahead_minimum,
    # next_month_minimum, their explain panels, and the email's lines and
    # "Move $Y" amount. Before this, the displayed lows sat above the
    # Forecast tab by this month's remaining card subscriptions on every
    # day after the next card payment.
    lookahead_window = _lookahead_window(
        db, user.id, account_id, as_of, proposal=proposal, overrides=overrides,
    )
    # Safety Margin's low: today through the END of next calendar month,
    # sliced from lookahead_window with the same floor rule (`floor_balances`, approved
    # 2026-11-06). The 3-month low used to be its starting point, so a dip
    # two months out (a big yearly bill) could drag this month's and this
    # week's figures negative for weeks before it mattered. That low is now
    # a warning signal instead: lookahead_minimum + lookahead_status below.
    _nm_start, safety_window_end, _ = _next_calendar_month_bounds(as_of)
    # Since 2026-11-30 the window ends at the payment of the statement being
    # spent into now (see _safety_cycle), so a charge made today is covered
    # through the day it leaves checking. No qualifying card keeps the old end.
    safety_cycle = _safety_cycle(active_cards, as_of)
    if safety_cycle is not None:
        safety_window_end = safety_cycle.payoff_date
    if lookahead_window.days:
        safety_low, safety_low_date = _floor_minimum(
            lookahead_window.days, lookahead_window.floor, as_of, end=safety_window_end,
        )
    else:
        safety_low, safety_low_date = Decimal("0"), None
    # The panel shows the low day's REAL projected balance (what the Forecast
    # tab draws), then each locked payment added back, so the rows sum to
    # `safety_low`, the floor Safety Margin uses.
    safety_low_real, safety_low_add_backs = safety_low, []
    if safety_low_date is not None:
        for i, day in enumerate(lookahead_window.days):
            if day.date == safety_low_date:
                safety_low_real = day.projected_balance
                if i < len(lookahead_window.add_backs):
                    safety_low_add_backs = list(lookahead_window.add_backs[i])
                break
    display_window =_lookahead_window(
        db, user.id, account_id, as_of, proposal=proposal, overrides=overrides,
        include_unbilled_card_bills=True,
    )
    display_min, display_min_date = display_window.minimum, display_window.minimum_date
    next_month_min, next_month_min_date, _next_month_start, next_month_label = _next_month_minimum(
        display_window, as_of,
    )
    move_to_checking_needed = (
        _round_up_to_thousand(-next_month_min)
        if next_month_min_date is not None and next_month_min < 0
        else Decimal("0.00")
    )
    safety_cushion = (
        cushion_for(user)
    )
    # A low inside a locked statement-payment dip shows its true amount but
    # raises no cushion alarm (owner, 2026-11-29: "Show it, no alarm"): the
    # cushion rule reads the masked low; only a true low below $0 is danger.
    if display_window.days:
        masked_display_min, _ = _floor_minimum(
            display_window.days, floor_balances(display_window.days, active_cards), as_of,
        )
    else:
        masked_display_min = display_min
    display_status = (
        "danger" if display_min < 0 else lookahead_status(masked_display_min, safety_cushion)
    )
    # Safety Margin does NOT subtract card spending -- unlike Left to
    # Spend, safety_low here (quarter_min in the history below) is a
    # CHECKING-account balance that the new spending has already flowed through (a card swipe debits checking the
    # moment the statement's payoff hits the forecast's due-date injection;
    # the money isn't sitting outside quarter_min waiting to be counted).
    # An earlier version subtracted it here too, on the theory that this
    # metric (then called "Not Saving") needed its own view of "new
    # spending" the way Left to Spend does -- that was the same shape of
    # double-count as the Left to Spend bug above, just on the other
    # formula. the user caught it directly in his
    # spreadsheet 2026-08-13 and rewrote '2026 Overview'!B18 to
    # "=B25-(Budget!F2-SUMIF(Budget!C22:C40,'<='&DAY(B11),Budget!B22:B40))" --
    # quarter minimum minus only the recurring card bills not yet charged
    # this month, nothing else. Do not re-add a card-spending term to
    # make this look symmetric with Left to Spend -- they aren't, by design.
    #
    # This formula is right -- resolved 2026-08-13 after two rounds against
    # the user's spreadsheet. The app's original $300.00 vs the sheet's $650.00 on
    # 8/25 traced to real gaps in the app's data, not this formula:
    #   1. "Holland Vacation" (-$900.00) is a real purchase the user puts on his
    #      Chase card, but PlannedExpense had no way to route a one-off to a
    #      card -- see forecast_engine.py's card_planned_by_date, added to
    #      fix exactly this. It now waits for Chase's real payoff cycle
    #      (statement closes the 28th, due the 25th of the FOLLOWING month --
    #      see _card_payoff_date_for_charge) instead of hitting checking on
    #      the day of the trip. That alone moved the 8/25 quarter minimum
    #      from $300.00 to $1,200.00.
    #   2. The SS wage-base crossing: the app computes it dynamically from
    #      the user's configured ss_wage_base (184,500, confirmed current --
    #      2026 tax data) and his actual paycheck history, landing on 8/14.
    #      The sheet still hardcodes a 9/15 crossing, a manual guess from
    #      when it was last written by hand -- the app is ahead of the
    #      sheet here, not behind it, and this is expected to stay a
    #      permanent (small, ~$410/paycheck) divergence until the user updates
    #      the sheet formula to match.
    #
    # v20: an early-charged card bill (real charge already on its card, bill
    # dated after as_of) is added back only when the low is on/after the payoff
    # that holds the charge in this walk; before it the money has not left
    # checking yet and the bill must stay subtracted (see _unheld_early_charge).
    safety_charged = charged_so_far - _unheld_early_charge(
        parts.early_charged_bills, active_cards, lookahead_window.days, as_of, safety_low_date,
    )
    safety_margin = safety_low - cc_budget_total + safety_charged

    safety_margin_weekly, days_remaining = _weekly_allowance(safety_margin, as_of)

    # Both weekly figures prorate their own monthly value by the same share of
    # the month remaining. This is the model the user's spreadsheet uses, confirmed
    # to the cent against it on 2026-08-16: Left to Spend -400.00 * 0.4375 =
    # -175.00 and Safety Margin 2400.00 * 0.4375 = 1050.00, where 0.4375 is
    # one week of the 2.2857 remaining. The transaction-driven pacer below is
    # a different model -- it re-slices the pool each Sunday, so the number
    # jumps at a week boundary (Sat -40.00 -> Sun 600.00 on real data) and
    # never lines up with the sheet. Kept for spendable_today's pacing detail
    # and because it does catch discretionary checking spend that
    # left_to_spend is blind to, but it is no longer the headline number.
    # Bonus-as-reserve strategy (the user, 2026-08-16). He does not save monthly
    # out of income -- a big annual bonus funds the gap, and the useful
    # question is therefore "how much must sit in savings to cover the gap
    # until the next one?" rather than "did I save this month?".
    #
    # The shortfall is taken from left_to_spend rather than a trailing average
    # of discretionary spend. A trailing average is available and looks
    # authoritative, but it double-counts against monthly_expenses in ways
    # that are not reconciled (it read $7,480/mo against a $2,000.00 pool on
    # real data, which cannot be true of an account that is growing).
    # left_to_spend is the figure verified against the user's spreadsheet, so it is
    # the one worth extrapolating from. It is a snapshot at as_of, so it does
    # not know what will still be charged this month -- the reserve is a
    # planning figure, not a promise.
    shortfall_this_month = max(-left_to_spend, Decimal("0.00"))
    months_left_in_year = 12 - as_of.month + 1
    reserve_needed = (shortfall_this_month * months_left_in_year).quantize(Decimal("0.01"))

    savings_balance = sum(
        (acct.current_balance for acct in db.query(models.Account).filter(
            models.Account.user_id == user.id,
            models.Account.is_active == True,
            models.Account.type.in_([models.AccountType.savings, models.AccountType.money_market]),
            models.Account.is_emergency_fund == False,
        ).all()),
        Decimal("0"),
    )

    # What each threshold actually decides, per the user (2026-08-16). These are
    # not two views of one health bar: crossing zero on the weekly spendable
    # means "skip this month's savings transfer", while crossing zero on
    # safety margin means "pull money back OUT of savings". Computing the
    # consequence here keeps that arithmetic out of the UI and the email,
    # which both need the same answer.
    #
    # savings_budget is the right term for the skip math (not
    # user.transfer_increment, which happens to be the same $1,000 today):
    # leftover subtracted exactly this amount up front, so declining the
    # transfer adds back exactly this amount and nothing else.
    left_to_spend_if_savings_skipped = left_to_spend + savings_budget

    # Pull-from-savings is sized in whole transfer increments because that is
    # how the transfer actually gets made -- a $1,412 shortfall against a
    # $1,000 increment means moving $2,000, not $1,412.
    increment = user.transfer_increment or Decimal("1000.00")
    if safety_margin < 0 and increment > 0:
        steps = (-safety_margin / increment).to_integral_value(rounding=ROUND_CEILING)
        savings_pull_needed = (steps * increment).quantize(Decimal("0.01"))
    else:
        savings_pull_needed = Decimal("0.00")

    left_to_spend_weekly, _ = _weekly_allowance(left_to_spend, as_of)
    weekly_spendable = compute_weekly_spendable(db, user.id, leftover, as_of)

    # Daily pace divides the same prorated weekly figure, so the two agree.
    days_left_in_week = weekly_spendable.days_left_in_week
    spendable_today = (left_to_spend_weekly / Decimal(days_left_in_week)).quantize(Decimal("0.01"))
    # Safety Margin's own per-day figure, same shape as spendable_today --
    # safety_margin_weekly prorated by the same days-left-this-week divisor,
    # quantized the same way (the user, 2026-10-29).
    safety_margin_today = (safety_margin_weekly / Decimal(days_left_in_week)).quantize(Decimal("0.01"))
    # The hero figure spreads the full Safety Margin over the days until the
    # anchor card's statement closes (inclusive of today, at least 1), so it does
    # not collapse on the last day of a month. No cycle: today's per-day figure.
    if safety_cycle is not None:
        safety_cycle_days = max(1, (safety_cycle.close_date - as_of).days + 1)
        safety_margin_per_day = (safety_margin / Decimal(safety_cycle_days)).quantize(Decimal("0.01"))
    else:
        safety_cycle_days = None
        safety_margin_per_day = safety_margin_today

    cards = [
        CardSnapshot(
            id=c.id, name=c.name, current_balance=c.current_balance,
            balance_due=c.balance_due,
            pending_charges=spending.pending_by_card[c.id], credit_limit=c.credit_limit,
            utilization_pct=round(float(c.current_balance) / float(c.credit_limit) * 100, 1) if c.credit_limit else 0.0,
            due_day=c.due_day,
            statement_stale_reason=card_stale_reasons[c.id],
        )
        for c in active_cards
    ]

    _week_total, categories, top_merchants = spending_breakdown(db, user.id, as_of - timedelta(days=6), as_of)

    def weekly_explanation(title: str, source_label: str, source_amount, weekly_amount):
        # Mirrors _weekly_allowance exactly: whole amount in the last week,
        # otherwise divided by the exact number of weeks left.
        builder = ExplainBuilder(title)
        if days_remaining <= 7:
            builder.start(source_label, source_amount, note="Last week of the month: the whole amount")
        else:
            builder.start(source_label, source_amount).divide(
                "Weeks left in the month", Decimal(days_remaining) / Decimal(7),
                note=f"{days_remaining} days left ÷ 7",
            )
        return builder.build(weekly_amount)

    # Notes are static text with no figures: the frontend renders
    # ExplainChild.note unmasked (maskIfHidden only ever wraps `amount`).
    # The date in the label is not a balance.
    since = f"{month_start:%b %-d}"
    card_children = [
        ExplainChild(
            label=f"{c.name}: purchases since {since}",
            amount=spending.by_card[c.id],
            note="returns subtract, card payments excluded",
        ) if c.id in fed_ids else ExplainChild(
            label=f"{c.name}: balance since its last statement (this card's feed sends no transactions)",
            amount=spending.by_card[c.id],
            note="current balance − last statement + pending charges",
        )
        for c in active_cards
    ]
    pending_children = [
        ExplainChild(label=c.name, amount=spending.pending_by_card[c.id], note="charged but not posted yet")
        for c in fed_cards
    ]
    def _includes_sentence(note: str | None) -> str:
        # "after the {card} statement payment" -> the explain's own phrasing.
        if not note:
            return ""
        card = note.removeprefix("after the ").removesuffix(" statement payment")
        return f" Includes the {card} statement payment already scheduled."

    def _low_note(low_date: date | None, cause: str | None) -> str:
        return (
            "Lowest projected checking balance in the next 3 months"
            + (f", on {low_date:%b %-d}" if low_date else "")
            + "."
            + _includes_sentence(cause)
        )
    # Safety Margin's starting low is the window's lowest point, from its own
    # walk, which leaves this month's not-yet-charged card bills out (they're
    # subtracted on the next row), so it can read higher than "Lowest next
    # month" shown elsewhere. The note says so rather than letting the two
    # look like a mismatch.
    safety_low_note = (
        f"Lowest projected checking balance from today through {safety_window_end:%b %-d}"
        + (f", on {safety_low_date:%b %-d}" if safety_low_date else "")
        + ". This is the real projected balance, every card payment before it already taken out."
        + (" A statement payment already locked in is added back on the next row(s)."
           if safety_low_add_backs else "")
        + " Leaves out this month's card bills not charged yet; they're subtracted below."
        + " Lows further out show as a warning on the 3-month lowest point instead."
    )
    # The card payments standing between today and each low point, read off
    # the SAME walk that low came from (the user's ask, 2026-10-29) -- never
    # an extra build_forecast call. The recent-statement-close heads-up is
    # lookahead_minimum only, per the same ask.
    safety_cc_line_children = _cc_line_children(lookahead_window.days, as_of, safety_low_date)
    lookahead_informational_children = (
        _cc_line_children(display_window.days, as_of, display_min_date)
        + _recent_close_children(active_cards, as_of)
    )
    def _ladder_cc_note(t):
        return _cc_basis_note(t.basis) if t.name.startswith(("CC Payment: ", "CC Estimate: ")) else None

    # The ladder starts on the bank balance (the checking_balance reading's figure).
    _checking = db.get(models.Account, account_id)
    _bank_kwargs = {} if _checking is None else {
        "bank_balance": checking_balance_with_pending(db, _checking, as_of),
        "pending_rows": checking_pending_rows(db, _checking, as_of),
    }
    # Each low as a ladder of the walk entries behind it (low_point_explain);
    # None (the walk can't be replayed to that day) keeps today's single row.
    safety_ladder = low_point_ladder(
        lookahead_window.days, safety_low_date, as_of=as_of, title="Safety Margin",
        note=safety_low_note, child_note=_ladder_cc_note, **_bank_kwargs,
    )
    safety_margin_builder = ExplainBuilder("Safety Margin")
    if safety_ladder is not None and safety_ladder.result == safety_low_real:
        safety_margin_builder.rows.extend(safety_ladder.rows[:-1])
    else:
        safety_margin_builder.start(
            f"Lowest point through {safety_window_end:%b %-d}", safety_low_real, note=safety_low_note,
            informational_children=safety_cc_line_children,
        )
    for card_name, add_back in safety_low_add_backs:
        safety_margin_builder.add(
            f"Locked {card_name} payment added back", add_back,
            note="Already scheduled and fixed, so it is not what limits spending",
        )
    safety_margin_builder = (
        safety_margin_builder
            .subtract("This month's card bills", cc_budget_total,
                      note="Every recurring subscription charged to a card this month")
            .add("Card bills already charged", safety_charged,
                 note="Already posted, so already inside the projected balance")
    )
    left_to_spend_builder = (
        ExplainBuilder("Left to Spend")
            .start("Leftover", leftover, note="Income after bills, one-offs, savings and groceries",
                   children=leftover_children(parts))
            .subtract("Card spending this month", card_spending_this_month,
                      note=f"Posted card purchases since {since}, returns subtracted, card payments excluded",
                      children=card_children)
            .subtract("Pending charges", pending_charges_total,
                      note="Card charges not posted yet", children=pending_children)
            .add("Card bills already charged", charged_so_far,
                 note="Recurring card subscriptions already posted this month (already inside card spending)")
    )
    if one_offs_on_card:
        left_to_spend_builder.add(
            "Card one-offs already charged", one_offs_on_card,
            note="Planned one-offs settled on a card this month (already inside card spending)",
        )
    lookahead_note = _low_note(display_min_date, _cause_note(display_window, display_min_date))
    next_month_note = (
        "Lowest projected checking balance next month"
        + (f", on {next_month_min_date:%b %-d}" if next_month_min_date else "")
        + "."
        + _includes_sentence(_cause_note(display_window, next_month_min_date))
    )
    lookahead_explanation = low_point_ladder(
        display_window.days, display_min_date, as_of=as_of, title="3-month lowest point",
        note=lookahead_note, note_on_result=True, child_note=_ladder_cc_note, **_bank_kwargs,
        start_informational_children=_recent_close_children(active_cards, as_of),
    )
    if lookahead_explanation is None or lookahead_explanation.result != display_min:
        lookahead_explanation = ExplainBuilder("3-month lowest point").start(
            "Lowest projected checking balance", display_min, note=lookahead_note,
            informational_children=lookahead_informational_children,
        ).build(display_min)
    next_month_explanation = low_point_ladder(
        display_window.days, next_month_min_date, as_of=as_of, title=f"Lowest point in {next_month_label}",
        note=next_month_note, note_on_result=True, child_note=_ladder_cc_note, **_bank_kwargs,
    )
    if next_month_explanation is None or next_month_explanation.result != next_month_min:
        next_month_explanation = ExplainBuilder(f"Lowest point in {next_month_label}").start(
            "Lowest projected checking balance", next_month_min, note=next_month_note,
            informational_children=_cc_line_children(display_window.days, as_of, next_month_min_date),
        ).build(next_month_min)
    explain = {
        "left_to_spend": left_to_spend_builder.build(left_to_spend),
        "spendable_week": weekly_explanation(
            "Spendable this week", "Left to Spend", left_to_spend, left_to_spend_weekly),
        "spendable_today": ExplainBuilder("Spendable today")
            .start("Spendable this week", left_to_spend_weekly)
            .divide("Days left this week", Decimal(days_left_in_week))
            .build(spendable_today),
        "safety_margin": safety_margin_builder.build(safety_margin),
        "safety_margin_week": weekly_explanation(
            "Safety Margin (this week)", "Safety Margin", safety_margin, safety_margin_weekly),
        "safety_margin_today": ExplainBuilder("Safety Margin today")
            .start("Safety Margin (this week)", safety_margin_weekly)
            .divide("Days left this week", Decimal(days_left_in_week))
            .build(safety_margin_today),
        "safety_margin_per_day": (
            ExplainBuilder("Safety Margin per day")
            .start("Safety Margin", safety_margin)
            .divide(
                f"Days left until {safety_cycle.card_name} closes {safety_cycle.close_date:%b %-d} (including today)",
                Decimal(safety_cycle_days),
            )
            .build(safety_margin_per_day)
            if safety_cycle is not None
            else ExplainBuilder("Safety Margin per day")
            .start("Safety Margin today", safety_margin_today)
            .build(safety_margin_per_day)
        ),
        "lookahead_minimum": lookahead_explanation,
        "next_month_minimum": next_month_explanation,
    }

    return BudgetSnapshot(
        as_of=as_of,
        leftover=leftover,
        left_to_spend=left_to_spend,
        left_to_spend_weekly=left_to_spend_weekly,
        savings_budget=savings_budget,
        shortfall_this_month=shortfall_this_month,
        reserve_needed=reserve_needed,
        savings_balance=savings_balance,
        months_left_in_year=months_left_in_year,
        left_to_spend_if_savings_skipped=left_to_spend_if_savings_skipped,
        savings_pull_needed=savings_pull_needed,
        spendable_today=spendable_today,
        days_left_in_week=weekly_spendable.days_left_in_week,
        on_pace=left_to_spend_weekly >= 0,
        safety_margin=safety_margin,
        safety_margin_weekly=safety_margin_weekly,
        safety_margin_today=safety_margin_today,
        safety_cycle_card=safety_cycle.card_name if safety_cycle else None,
        safety_cycle_close_date=safety_cycle.close_date if safety_cycle else None,
        safety_cycle_days=safety_cycle_days,
        safety_margin_per_day=safety_margin_per_day,
        pending_cards_count=pending_cards_count,
        pending_cards_total=pending_cards_total,
        days_remaining_in_month=days_remaining,
        lookahead_minimum=display_min,
        lookahead_minimum_date=display_min_date,
        lookahead_minimum_note=_cause_note(display_window, display_min_date),
        # Slices display_window (not Safety Margin's walk) so the lowest bar
        # equals lookahead_minimum.
        weekly_lows=_weekly_lows(display_window, as_of, safety_cushion),
        lookahead_status=display_status,
        safety_cushion=safety_cushion,
        next_month_minimum=next_month_min,
        next_month_minimum_date=next_month_min_date,
        next_month_minimum_note=_cause_note(display_window, next_month_min_date),
        next_month_label=next_month_label,
        move_to_checking_needed=move_to_checking_needed,
        explain=explain,
        cards=cards,
        categories=categories,
        top_merchants=top_merchants,
    )
