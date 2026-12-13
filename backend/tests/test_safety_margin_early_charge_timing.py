"""Safety Margin adds an early-charged card bill back only once the walk's low holds it (calc v20).

A card bill whose real charge already sits on its card (pending, up to 7 days
before the bill's date) is paid by that card's payoff in the Safety walk: the
cycle estimate's payment when the card has one (the charge is in its
`carried`), otherwise the subscription-fallback payoff. A low dated BEFORE that
payoff does not contain the money, so the bill must stay subtracted; v18 added
it back at once and read Safety Margin high by the bill until its date.

Every figure comes from the real `compute_budget_snapshot` walk. Each test also
asserts where the low sits relative to the holding payoff so it cannot pass
vacuously. All names and amounts are invented; the repo is public.
"""
from datetime import date, datetime
from decimal import Decimal

import pytest

from backend import models
from backend.services import budget_snapshot as bs
from backend.services.budget_snapshot import compute_budget_snapshot

AS_OF = date(2026, 10, 3)
BILL_DAY = 8
CHARGE_ON = date(2026, 10, 2)
PAYOFF = date(2026, 11, 25)   # the card's payoff for a charge made after the 10/28 close
AMOUNT = Decimal("15.00")


@pytest.fixture
def freeze(monkeypatch):
    def _freeze(today: date) -> None:
        class _FixedDate(date):
            @classmethod
            def today(cls):
                return today
        monkeypatch.setattr("backend.services.forecast_engine.date", _FixedDate)
        monkeypatch.setattr("backend.services.budget_snapshot.date", _FixedDate)
    return _freeze


@pytest.fixture
def spy(monkeypatch):
    """Records the low date and unheld amount `compute_budget_snapshot` used."""
    seen: dict = {}
    real = bs._unheld_early_charge

    def _spy(early_bills, active_cards, days, as_of, low_date):
        seen["low_date"] = low_date
        seen["bills"] = early_bills
        seen["unheld"] = real(early_bills, active_cards, days, as_of, low_date)
        return seen["unheld"]
    monkeypatch.setattr(bs, "_unheld_early_charge", _spy)
    return seen


def _scenario(db, *, locked: bool, as_of: date = AS_OF, bill_day: int = BILL_DAY, charge: bool,
              paychecks: tuple[int, ...] = (1, 15), rent_day: int = 3, checking: str = "6000.00",
              income_end: date | None = None):
    user = models.User(username=f"sm{int(locked)}{int(charge)}{bill_day}{as_of.day}{rent_day}{paychecks}",
                       hashed_password="x", display_name="p")
    db.add(user)
    db.flush()
    acct = models.Account(user_id=user.id, name="Checking", type=models.AccountType.checking,
                          current_balance=Decimal(checking))
    db.add(acct)
    card = models.CreditCard(
        user_id=user.id, name="Test Visa", credit_limit=Decimal("20000"), statement_day=28, due_day=25,
        current_balance=Decimal("6000") if locked else Decimal("0"),
        balance_due=Decimal("5000") if locked else Decimal("0"),
        pending_charges=Decimal("0"), pending_charges_updated_at=datetime.utcnow(),
        next_payment_date=date(2026, 10, 25) if locked else None,
    )
    db.add(card)
    db.flush()
    for d in paychecks:
        db.add(models.RecurringItem(
            user_id=user.id, account_id=acct.id, name=f"Pay{d}", amount=Decimal("2500"),
            type=models.RecurringType.income, frequency=models.RecurringFrequency.monthly,
            day_of_month=d, start_date=date(2026, 1, 1), end_date=income_end))
    db.add(models.RecurringItem(
        user_id=user.id, account_id=acct.id, card_id=card.id, name="Acme Stream", amount=AMOUNT,
        type=models.RecurringType.expense, frequency=models.RecurringFrequency.monthly,
        day_of_month=bill_day, start_date=date(2026, 1, 1)))
    db.add(models.RecurringItem(
        user_id=user.id, account_id=acct.id, name="Rent", amount=Decimal("2000"),
        type=models.RecurringType.expense, frequency=models.RecurringFrequency.monthly,
        day_of_month=rent_day, start_date=date(2026, 1, 1)))
    db.flush()
    if charge:
        db.add(models.CardPendingTransaction(
            user_id=user.id, card_id=card.id, external_id="p1", date=as_of.replace(day=as_of.day - 1),
            amount=AMOUNT, merchant="ACME STREAM", synced_at=datetime.combine(as_of, datetime.min.time())))
        card.pending_charges = AMOUNT
    db.commit()
    return user, acct


def _margin(db, freeze, spy, **kw):
    as_of = kw.get("as_of", AS_OF)
    freeze(as_of)
    spy.clear()
    user, acct = _scenario(db, **kw)
    snap = compute_budget_snapshot(db, user, acct.id, as_of=as_of)
    return snap.safety_margin, dict(spy)


def _pair(db, freeze, spy, **kw):
    without, _ = _margin(db, freeze, spy, charge=False, **kw)
    with_charge, seen = _margin(db, freeze, spy, charge=True, **kw)
    return without, with_charge, seen


def test_cycle_estimate_card_low_before_the_payoff_keeps_the_bill_subtracted(db_session, freeze, spy):
    without, with_charge, seen = _pair(db_session, freeze, spy, locked=True)
    assert seen["bills"] and seen["low_date"] < PAYOFF        # not vacuous: low precedes the payoff
    assert seen["unheld"] == AMOUNT
    assert with_charge == without


def test_cycle_estimate_card_low_on_the_payoff_counts_the_bill_once(db_session, freeze, spy):
    # Paychecks on the 1st/15th only reach the payoff day after the 11/1 and
    # 11/15 deposits, so a lone late paycheck puts the low at the payoff.
    without, with_charge, seen = _pair(
        db_session, freeze, spy, locked=True, paychecks=(28,), rent_day=3)
    assert seen["bills"] and seen["low_date"] >= PAYOFF       # not vacuous
    assert seen["unheld"] == Decimal("0")
    assert with_charge == without


def test_no_estimate_card_low_before_the_payoff_keeps_the_bill_subtracted(db_session, freeze, spy):
    without, with_charge, seen = _pair(db_session, freeze, spy, locked=False)
    assert seen["bills"] and seen["low_date"] < PAYOFF
    assert seen["unheld"] == AMOUNT
    assert with_charge == without


def test_no_estimate_card_low_on_the_payoff_counts_the_bill_once(db_session, freeze, spy):
    # One paycheck on 10/5 and rent every month after: the balance only falls,
    # so the low is the last day of the window, the 11/25 payoff itself.
    without, with_charge, seen = _pair(
        db_session, freeze, spy, locked=False, paychecks=(5,), rent_day=6, income_end=date(2026, 10, 31))
    assert seen["bills"] and seen["low_date"] >= PAYOFF
    assert seen["unheld"] == Decimal("0")
    assert with_charge == without


def _charged_row(snap) -> Decimal:
    return next(r.amount for r in snap.explain["safety_margin"].rows if r.label == "Card bills already charged")


def test_date_passed_bill_is_still_added_back_whatever_the_low(db_session, freeze, spy):
    """A bill dated on/before as_of is charged for certain: its add-back never
    waits on the low (behaviour unchanged since before v20)."""
    freeze(AS_OF)
    user, acct = _scenario(db_session, locked=True, charge=False, bill_day=1)
    snap = compute_budget_snapshot(db_session, user, acct.id, as_of=AS_OF)
    assert spy["bills"] == ()                    # nothing early-charged: this is the date rule
    assert spy["low_date"] < PAYOFF              # the low precedes the payoff, and the add-back still stands
    assert _charged_row(snap) == AMOUNT


def test_explain_shows_the_early_bill_only_once_the_low_holds_it(db_session, freeze, spy):
    freeze(AS_OF)
    user, acct = _scenario(db_session, locked=True, charge=True)
    snap = compute_budget_snapshot(db_session, user, acct.id, as_of=AS_OF)
    assert spy["low_date"] < PAYOFF and spy["unheld"] == AMOUNT
    assert _charged_row(snap) == Decimal("0")
