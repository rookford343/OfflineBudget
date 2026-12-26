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
import itertools
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from backend import models
from backend.services import budget_snapshot as bs
from backend.schemas import ForecastTransaction
from backend.services.budget_snapshot import EarlyChargedBill, compute_budget_snapshot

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


_SEQ = itertools.count()


def _scenario(db, *, locked: bool, as_of: date = AS_OF, bill_day: int = BILL_DAY, charge: bool,
              paychecks: tuple[int, ...] = (1, 15), rent_day: int = 3, checking: str = "6000.00",
              income_end: date | None = None, posted: bool = False, charge_on: date | None = None,
              balance_as_of: datetime | None = None, balance_includes_charge: bool = True,
              next_payment: date | None = None, statement_includes_charge: bool = False,
              source=models.CardTransactionSource.bank_sync):
    """`posted` puts the early charge on the card as a posted row instead of a
    pending one; then `balance_includes_charge` says whether the card's
    current balance already holds it (a refreshed balance), and
    `balance_as_of` stamps the card's last refresh. `statement_includes_charge`
    folds the charge into the locked statement amount. `next_payment` moves the
    locked payoff date (default the 10/25 payoff, already behind the walk)."""
    user = models.User(username=f"sm{next(_SEQ)}", hashed_password="x", display_name="p")
    db.add(user)
    db.flush()
    acct = models.Account(user_id=user.id, name="Checking", type=models.AccountType.checking,
                          current_balance=Decimal(checking))
    db.add(acct)
    on_card = AMOUNT if charge else Decimal("0")
    current = Decimal("6000") + (on_card if posted and balance_includes_charge else Decimal("0"))
    due = Decimal("5000") + (on_card if statement_includes_charge else Decimal("0"))
    card = models.CreditCard(
        user_id=user.id, name="Test Visa", credit_limit=Decimal("20000"), statement_day=28, due_day=25,
        current_balance=current if locked else Decimal("0"),
        balance_due=due if locked else Decimal("0"),
        pending_charges=Decimal("0"), pending_charges_updated_at=datetime.utcnow(),
        next_payment_date=(next_payment or date(2026, 10, 25)) if locked else None,
        balance_as_of=balance_as_of,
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
        when = charge_on or as_of.replace(day=as_of.day - 1)
        if posted:
            db.add(models.CreditCardTransaction(
                user_id=user.id, card_id=card.id, date=when, amount=AMOUNT, merchant="ACME STREAM", source=source))
        else:
            db.add(models.CardPendingTransaction(
                user_id=user.id, card_id=card.id, external_id="p1", date=when,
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


# ── v21: holding payoff by charge date, refresh-gated add-back, card_id matching ──

CLOSE_AS_OF = date(2026, 10, 29)        # the 10/28 statement has just closed
STATEMENT_PAYOFF = date(2026, 11, 25)   # that statement's payoff (locked once entered)


def test_scenario_f_charge_on_the_closed_statement_is_held_by_the_locked_payoff(db_session, freeze, spy):
    """A charge made before the 10/28 close sits on that statement, so the
    locked 11/25 payoff pays it, not the next cycle's estimate. v20 only looked
    for an estimate line, found none dated on the charge's payoff, and left the
    bill subtracted: Safety Margin read low by the bill."""
    kw = dict(locked=True, as_of=CLOSE_AS_OF, bill_day=30, charge_on=date(2026, 10, 27), posted=True,
              next_payment=STATEMENT_PAYOFF, statement_includes_charge=True, paychecks=(25,),
              balance_as_of=datetime(2026, 10, 29, 6, 0))
    without, _ = _margin(db_session, freeze, spy, charge=False, **kw)
    with_charge, seen = _margin(db_session, freeze, spy, charge=True, **kw)
    # not vacuous: the low is past the locked payoff but before the next cycle's estimate
    assert seen["bills"] and STATEMENT_PAYOFF <= seen["low_date"] < date(2026, 12, 25)
    assert seen["unheld"] == Decimal("0")
    assert with_charge == without


def test_scenario_g_charge_after_the_cards_last_refresh_is_not_added_back(db_session, freeze, spy):
    """The posted charge is dated after the card's last balance refresh, so
    the cycle estimate's carried balance does not hold it. It must stay
    subtracted even though the low is past the payoff (pre-v21 it was added
    back and Safety Margin read high by the bill)."""
    kw = dict(locked=True, posted=True, paychecks=(28,), rent_day=3)
    without, _ = _margin(db_session, freeze, spy, charge=False, **kw)
    stale, seen = _margin(db_session, freeze, spy, charge=True, balance_includes_charge=False,
                          balance_as_of=datetime(2026, 10, 1, 6, 0), **kw)
    assert seen["bills"] and seen["low_date"] >= PAYOFF               # not vacuous: low is past the payoff
    assert seen["unheld"] == AMOUNT
    assert stale == without


def test_charge_on_or_before_the_refresh_is_added_back(db_session, freeze, spy):
    """The same charge with the balance refreshed after it is held, so the
    add-back stands (G's control)."""
    kw = dict(locked=True, posted=True, paychecks=(28,), rent_day=3)
    without, _ = _margin(db_session, freeze, spy, charge=False, **kw)
    fresh, seen = _margin(db_session, freeze, spy, charge=True, balance_includes_charge=True,
                          balance_as_of=datetime(2026, 10, 2, 23, 0), **kw)
    assert seen["unheld"] == Decimal("0") and seen["low_date"] >= PAYOFF
    assert fresh == without


# ── _unheld_early_charge branches, on hand-built walks ──

def _card(card_id: int, name: str = "Test Visa"):
    return SimpleNamespace(id=card_id, name=name, statement_day=28, due_day=25)


def _line(card_id: int, name: str, kind: str, *, locked: bool = False, **basis):
    return ForecastTransaction(
        name=f"{'CC Payment' if locked else 'CC Estimate'}: {name}", amount=Decimal("-100"), type="expense",
        category_name=None, is_actual=False, is_cc_payment=True, is_cc_locked=locked,
        basis={"kind": kind, **basis}, card_id=card_id)


def _paycheck():
    return ForecastTransaction(
        name="Paycheck", amount=Decimal("1000"), type="income", category_name=None, is_actual=False)


def _walk(*dated_lines):
    return [SimpleNamespace(date=d, transactions=list(lines)) for d, lines in dated_lines]


def _bill(card_id: int, charged_on: date, due: date, amount: str = "15.00", in_balance: bool = True):
    return EarlyChargedBill(card_id, due, Decimal(amount), charged_on, in_balance)


CYCLE = dict(statement_date=date(2026, 10, 28))
UNIT_AS_OF = date(2026, 10, 3)
UNIT_CHARGE = date(2026, 10, 2)       # pays off 11/25
UNIT_DUE = date(2026, 10, 8)


def _unheld(bills, cards, days, low):
    return bs._unheld_early_charge(tuple(bills), cards, days, UNIT_AS_OF, low)


def test_unit_b_low_at_or_after_the_holding_payoff_holds_the_bill():
    days = _walk((PAYOFF, [_line(1, "Test Visa", "cycle_estimate", **CYCLE)]))
    bill = _bill(1, UNIT_CHARGE, UNIT_DUE)
    assert _unheld([bill], [_card(1)], days, PAYOFF) == Decimal("0")
    assert _unheld([bill], [_card(1)], days, date(2026, 12, 1)) == Decimal("0")
    assert _unheld([bill], [_card(1)], days, date(2026, 11, 24)) == Decimal("15.00")


def test_unit_c_no_early_bills_or_no_low_date_adds_nothing_back():
    days = _walk((PAYOFF, [_line(1, "Test Visa", "cycle_estimate", **CYCLE)]))
    assert _unheld([], [_card(1)], days, date(2026, 11, 1)) == Decimal("0")
    assert _unheld([_bill(1, UNIT_CHARGE, UNIT_DUE)], [_card(1)], days, None) == Decimal("0")


def test_unit_e_holding_payoff_outside_the_lookahead_keeps_the_bill_subtracted():
    days = _walk((date(2026, 10, 20), []), (date(2026, 11, 20), []))     # walk ends before 11/25
    assert _unheld([_bill(1, UNIT_CHARGE, UNIT_DUE)], [_card(1)], days, date(2026, 11, 20)) == Decimal("15.00")


def test_unit_h_two_bills_on_one_card_split_across_two_payoffs():
    """A charge before the 10/28 close is paid 11/25 (locked, the closed
    statement); one after it is paid 12/25 (the next cycle's estimate)."""
    days = _walk(
        (STATEMENT_PAYOFF, [_line(1, "Test Visa", "locked", locked=True, due_date=STATEMENT_PAYOFF)]),
        (date(2026, 11, 30), [_paycheck()]),     # ends the locked payoff's dip (v22)
        (date(2026, 12, 25), [_line(1, "Test Visa", "cycle_estimate", **CYCLE)]),
    )
    before_close = _bill(1, date(2026, 10, 27), date(2026, 10, 30), "15.00")
    after_close = _bill(1, date(2026, 10, 29), date(2026, 10, 31), "20.00")
    as_of = date(2026, 10, 29)
    low = date(2026, 12, 3)               # past the 11/25 payoff, before 12/25
    assert bs._unheld_early_charge((before_close, after_close), [_card(1)], days, as_of, low) == Decimal("20.00")
    assert bs._unheld_early_charge((before_close, after_close), [_card(1)], days, as_of, date(2026, 12, 25)) == Decimal("0")


def test_unit_i_early_bill_on_a_card_with_no_payoff_line_stays_subtracted():
    days = _walk((PAYOFF, [_line(2, "Other Card", "cycle_estimate", **CYCLE)]))
    assert _unheld([_bill(1, UNIT_CHARGE, UNIT_DUE)], [_card(1), _card(2, "Other Card")], days,
                   date(2026, 12, 1)) == Decimal("15.00")


def test_unit_flat_fallback_card_holds_the_bill_only_on_its_own_payoff():
    """A card with no cycle estimate pays the bill through the subscription
    fallback line on the bill's own payoff date."""
    days = _walk((PAYOFF, [_line(1, "Test Visa", "subscription_flat")]))
    bill = _bill(1, UNIT_CHARGE, UNIT_DUE)
    assert _unheld([bill], [_card(1)], days, PAYOFF) == Decimal("0")
    assert _unheld([bill], [_card(1)], days, date(2026, 11, 24)) == Decimal("15.00")
    # The fallback payoff includes the bill whatever the refresh date says.
    assert _unheld([_bill(1, UNIT_CHARGE, UNIT_DUE, in_balance=False)], [_card(1)], days, PAYOFF) == Decimal("0")


def test_unit_card_id_not_name_picks_the_holding_payoff():
    """Two active cards share a name. v20 matched on the label and could tell
    neither apart; each bill now follows its own card's line."""
    days = _walk(
        (PAYOFF, [_line(1, "Twin", "cycle_estimate", **CYCLE)]),
        (date(2026, 12, 25), [_line(2, "Twin", "cycle_estimate", **CYCLE)]),
    )
    cards = [_card(1, "Twin"), _card(2, "Twin")]
    low = date(2026, 12, 1)
    assert _unheld([_bill(1, UNIT_CHARGE, UNIT_DUE, "15.00")], cards, days, low) == Decimal("0")
    assert _unheld([_bill(2, UNIT_CHARGE, UNIT_DUE, "15.00")], cards, days, low) == Decimal("15.00")


def test_unit_stale_balance_keeps_a_cycle_estimate_bill_subtracted():
    days = _walk((PAYOFF, [_line(1, "Test Visa", "cycle_estimate", **CYCLE)]))
    stale = _bill(1, UNIT_CHARGE, UNIT_DUE, in_balance=False)
    assert _unheld([stale], [_card(1)], days, date(2026, 12, 1)) == Decimal("15.00")


# ── v21 review fixes: a pending charge is on no closed statement ──

@pytest.mark.parametrize("charge_day", [27, 28])
def test_pending_charge_before_or_on_close_is_not_held_by_the_locked_payoff(db_session, freeze, spy, charge_day):
    """Statement closes 10/28 and has been entered (locked 11/25 payoff). A
    pending charge dated before or on the close is still pending on 10/29, so
    it sits in `card_pending` (the next cycle's `carried`), not on that
    statement. The low (12/03) is past the locked payoff but before the 12/25
    estimate that holds it: the bill must stay subtracted."""
    kw = dict(locked=True, as_of=CLOSE_AS_OF, bill_day=30, charge_on=date(2026, 10, charge_day),
              next_payment=STATEMENT_PAYOFF, paychecks=(25,))
    without, _ = _margin(db_session, freeze, spy, charge=False, **kw)
    with_charge, seen = _margin(db_session, freeze, spy, charge=True, **kw)
    assert seen["bills"] and not seen["bills"][0].posted
    assert STATEMENT_PAYOFF <= seen["low_date"] < date(2026, 12, 25)   # not vacuous
    assert seen["unheld"] == AMOUNT
    assert with_charge == without


def test_manual_card_transaction_counts_as_in_the_balance(db_session, freeze, spy):
    """A hand-entered card row raises current_balance without moving
    balance_as_of, so a stamp older than the row must not make it look
    absent. A bank-synced row with the same stale stamp still does."""
    kw = dict(locked=True, posted=True, paychecks=(28,), rent_day=3,
              balance_as_of=datetime(2026, 10, 1, 6, 0), balance_includes_charge=True)
    without, _ = _margin(db_session, freeze, spy, charge=False, **kw)
    for source, expect_unheld in ((models.CardTransactionSource.bank_sync, AMOUNT),
                                  (models.CardTransactionSource.manual, Decimal("0"))):
        margin, seen = _margin(db_session, freeze, spy, charge=True, source=source, **kw)
        assert seen["low_date"] >= PAYOFF
        assert seen["unheld"] == expect_unheld
        assert (margin == without) == (expect_unheld == Decimal("0"))


def test_unit_low_inside_a_locked_holders_dip_keeps_the_bill_subtracted():
    """v22: the floor adds a locked payment back from its payoff day to the
    next income day, so a low there does not contain the charge the locked
    payoff holds. Once an income day has passed, it does."""
    days = _walk(
        (STATEMENT_PAYOFF, [_line(1, "Test Visa", "locked", locked=True, due_date=STATEMENT_PAYOFF)]),
        (date(2026, 11, 30), [_paycheck()]),
    )
    bill = _bill(1, date(2026, 10, 27), date(2026, 10, 30), "15.00")
    as_of = date(2026, 10, 29)
    for low in (STATEMENT_PAYOFF, date(2026, 11, 28)):
        assert bs._unheld_early_charge((bill,), [_card(1)], days, as_of, low) == Decimal("15.00")
    for low in (date(2026, 11, 30), date(2026, 12, 3)):
        assert bs._unheld_early_charge((bill,), [_card(1)], days, as_of, low) == Decimal("0")
