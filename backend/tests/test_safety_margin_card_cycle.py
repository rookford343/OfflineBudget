"""Safety Margin looks through the payment of the card cycle you spend into now.

Owner's choice, 2026-11-30. The Safety Margin walk used to stop at the end of
next calendar month, so a charge made today on a card that closes Dec 28 and
is paid Jan 25 sat outside the window. The window now ends at the payoff date
of the statement being spent into; a payoff whose statement already closed
stays locked and excluded.

Synthetic scenario (made-up amounts): checking $5,000.00, a $2,000.00
paycheck on the 1st, a card "Chase Sapphire" (closes 28th, due 25th) with a
closed $1,500.00 statement due Dec 25 (locked) and $6,000.00 of spend since the statement closed (current balance $7,500.00) that
makes the NEXT payoff (Jan 25) a big dip.
"""
from datetime import date
from types import SimpleNamespace

from decimal import Decimal

from backend import models
from backend.services import budget_snapshot
from backend.services.budget_snapshot import SafetyCycle, _safety_cycle, compute_budget_snapshot

CARD = "Chase Sapphire"
# Computed with the old end-of-next-month window before the change (2026-11-30).
LEFT_TO_SPEND_PINNED = Decimal("-4000.00")


def _freeze_today(monkeypatch, fixed: date) -> None:
    class _FixedDate(date):
        @classmethod
        def today(cls):
            return fixed
    monkeypatch.setattr("backend.services.forecast_engine.date", _FixedDate)
    monkeypatch.setattr("backend.services.budget_snapshot.date", _FixedDate)
    monkeypatch.setattr("backend.services.summary_generator.date", _FixedDate)


def _scenario(db, monkeypatch, today: date, with_card=True, statement_day=28):
    _freeze_today(monkeypatch, today)
    user = models.User(username="cyclemargin", hashed_password="x", display_name="T")
    db.add(user)
    db.flush()
    account = models.Account(
        user_id=user.id, name="Checking", type=models.AccountType.checking,
        current_balance=Decimal("5000.00"),
    )
    db.add(account)
    db.flush()
    if with_card:
        db.add(models.CreditCard(
            user_id=user.id, name=CARD, credit_limit=Decimal("20000.00"),
            statement_day=statement_day, due_day=25, is_active=True,
            current_balance=Decimal("7500.00"), balance_due=Decimal("1500.00"),
            pending_charges=Decimal("0"), next_payment_date=date(2026, 12, 25),
            monthly_spend_estimate=Decimal("6000.00"),
        ))
    db.add(models.RecurringItem(
        user_id=user.id, account_id=account.id, name="Paycheck",
        amount=Decimal("2000.00"), type=models.RecurringType.income,
        frequency=models.RecurringFrequency.monthly, day_of_month=1,
        start_date=date(2026, 1, 1),
    ))
    db.commit()
    return user, account


def _card(name, statement_day, due_day):
    return SimpleNamespace(name=name, statement_day=statement_day, due_day=due_day)


# -- _safety_cycle (pure) -----------------------------------------------------

def test_cycle_picks_latest_payoff_two_cards():
    cards = [_card("Apple", 31, 25), _card("Chase", 28, 25)]
    assert _safety_cycle(cards, date(2026, 11, 30)) == SafetyCycle(
        "Chase", date(2026, 12, 28), date(2027, 1, 25))


def test_cycle_tie_goes_to_earliest_close():
    cards = [_card("Apple", 31, 25), _card("Chase", 28, 25)]
    assert _safety_cycle(cards, date(2026, 12, 1)) == SafetyCycle(
        "Chase", date(2026, 12, 28), date(2027, 1, 25))


def test_cycle_closing_today_not_preferred_over_later_payoff():
    # Apple closes today (Nov 30) and pays Dec 25; Chase pays Jan 25.
    cards = [_card("Apple", 31, 25), _card("Chase", 28, 25)]
    assert _safety_cycle(cards, date(2026, 11, 30)).card_name == "Chase"


def test_cycle_none_without_cards_or_statement_day():
    assert _safety_cycle([], date(2026, 11, 30)) is None
    assert _safety_cycle([_card("X", None, 25), _card("Y", 28, None)], date(2026, 11, 30)) is None


# -- snapshot -----------------------------------------------------------------

def _old_window_margin(db, user, account, today):
    window = budget_snapshot._lookahead_window(
        db, user.id, account.id, today, include_unbilled_card_bills=False,
    )
    _, end, _ = budget_snapshot._next_calendar_month_bounds(today)
    low, _ = budget_snapshot._floor_minimum(window.days, window.mask, today, end=end)
    return low


def test_window_reaches_next_cycle_payoff(db_session, monkeypatch):
    today = date(2026, 11, 30)
    user, account = _scenario(db_session, monkeypatch, today)
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=today)
    window = budget_snapshot._lookahead_window(
        db_session, user.id, account.id, today, include_unbilled_card_bills=False,
    )
    low_through_payoff, low_date = budget_snapshot._floor_minimum(
        window.days, window.mask, today, end=date(2027, 1, 25),
    )
    assert low_date == date(2027, 1, 25)
    assert low_through_payoff < _old_window_margin(db_session, user, account, today)
    assert "through Jan 25" in str(snap.explain["safety_margin"])
    assert snap.safety_margin < _old_window_margin(db_session, user, account, today)


def test_locked_payoff_still_excluded(db_session, monkeypatch):
    today = date(2026, 11, 30)
    user, account = _scenario(db_session, monkeypatch, today)
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=today)
    window = budget_snapshot._lookahead_window(
        db_session, user.id, account.id, today, include_unbilled_card_bills=False,
    )
    _, low_date = budget_snapshot._floor_minimum(
        window.days, window.mask, today, end=date(2027, 1, 25),
    )
    assert low_date != date(2026, 12, 25)
    assert snap.safety_cycle_close_date == date(2026, 12, 28)


def test_per_day_spreads_to_close(db_session, monkeypatch):
    today = date(2026, 11, 30)
    user, account = _scenario(db_session, monkeypatch, today)
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=today)
    assert snap.safety_cycle_card == CARD
    assert snap.safety_cycle_close_date == date(2026, 12, 28)
    assert snap.safety_cycle_days == 29
    assert snap.safety_margin_per_day == (snap.safety_margin / 29).quantize(Decimal("0.01"))
    assert "safety_margin_per_day" in snap.explain


def test_month_end_no_collapse(db_session, monkeypatch):
    today = date(2026, 11, 30)
    user, account = _scenario(db_session, monkeypatch, today)
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=today)
    assert snap.safety_margin != 0
    assert snap.safety_margin_per_day != snap.safety_margin


def test_no_cards_falls_back_to_next_month_end(db_session, monkeypatch):
    today = date(2026, 11, 30)
    user, account = _scenario(db_session, monkeypatch, today, with_card=False)
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=today)
    assert snap.safety_cycle_card is None
    assert snap.safety_cycle_close_date is None
    assert snap.safety_cycle_days is None
    assert snap.safety_margin_per_day == snap.safety_margin_today
    assert snap.safety_margin == _old_window_margin(db_session, user, account, today)


def test_left_to_spend_unchanged(db_session, monkeypatch):
    today = date(2026, 11, 30)
    user, account = _scenario(db_session, monkeypatch, today)
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=today)
    assert snap.left_to_spend == LEFT_TO_SPEND_PINNED
