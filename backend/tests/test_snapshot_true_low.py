"""The Dashboard's displayed lows show the true low, locked payoff included.

Owner's choice, 2026-11-29: "Show true low, label it". A statement payment
that is already locked in dips the balance below every other day before the
next paycheck. The displayed lows (3-month low, next-month low, weekly bars)
now report that dip and name the card; Safety Margin still bars it from being
the floor.

Synthetic scenario (made-up amounts): checking $2,000.00, a card "Chase
Sapphire" with a statemented $1,500.00 due on the 25th (locked), a $2,000.00
paycheck on the 15th. The dip runs from the payoff day to the next paycheck.
"""
from datetime import date, timedelta
from decimal import Decimal

from backend import models
from backend.services import budget_snapshot
from backend.services.budget_snapshot import compute_budget_snapshot
from backend.services.forecast_engine import build_forecast

CARD = "Chase Sapphire"


def _freeze_today(monkeypatch, fixed: date) -> None:
    class _FixedDate(date):
        @classmethod
        def today(cls):
            return fixed
    monkeypatch.setattr("backend.services.forecast_engine.date", _FixedDate)
    monkeypatch.setattr("backend.services.budget_snapshot.date", _FixedDate)
    monkeypatch.setattr("backend.services.summary_generator.date", _FixedDate)


def _scenario(db, monkeypatch, today: date, due: date | None, balance_due="1500.00", pay_day=15,
              balance="2000.00", pay_start=date(2026, 1, 1)):
    _freeze_today(monkeypatch, today)
    user = models.User(username="truelow", hashed_password="x", display_name="T")
    db.add(user)
    db.flush()
    account = models.Account(
        user_id=user.id, name="Checking", type=models.AccountType.checking,
        current_balance=Decimal(balance),
    )
    db.add(account)
    db.flush()
    db.add(models.CreditCard(
        user_id=user.id, name=CARD, credit_limit=Decimal("10000.00"),
        statement_day=28, due_day=25, is_active=True,
        current_balance=Decimal(balance_due), balance_due=Decimal(balance_due),
        pending_charges=Decimal("0"), next_payment_date=due,
        monthly_spend_estimate=Decimal("1.00"),
    ))
    db.add(models.RecurringItem(
        user_id=user.id, account_id=account.id, name="Paycheck",
        amount=Decimal("2000.00"), type=models.RecurringType.income,
        frequency=models.RecurringFrequency.monthly, day_of_month=pay_day,
        start_date=pay_start,
    ))
    db.commit()
    return user, account


def _true_low(db, user, account, today, start=None, end=None):
    days = build_forecast(
        db, user.id, account.id, today - timedelta(days=45),
        budget_snapshot._months_ahead_end(today, 3),
        include_unbilled_card_bills=True,
    )
    live = [d for d in days if d.date >= today and (start is None or d.date >= start)
            and (end is None or d.date <= end)]
    low = min(d.projected_balance for d in live)
    first = next(d for d in live if d.projected_balance == low)
    return low, first.date, days


def _dip_day(days, today):
    return next(d.date for d in days if d.date >= today
                and any(t.is_cc_locked for t in d.transactions))


def test_display_low_includes_locked_payoff(db_session, monkeypatch):
    today = date(2026, 3, 20)
    user, account = _scenario(db_session, monkeypatch, today, date(2026, 3, 25))
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=today)
    low, low_date, days = _true_low(db_session, user, account, today)
    assert low_date == _dip_day(days, today) == date(2026, 3, 25)
    assert (snap.lookahead_minimum, snap.lookahead_minimum_date) == (low, low_date)
    assert snap.lookahead_minimum_note == f"after the {CARD} statement payment"


def test_next_month_low_includes_locked_payoff(db_session, monkeypatch):
    today = date(2026, 2, 20)
    # Paid on the 1st, so March's only dip is the locked payoff on 3/25.
    user, account = _scenario(db_session, monkeypatch, today, date(2026, 3, 25), pay_day=1)
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=today)
    start, end, _ = budget_snapshot._next_calendar_month_bounds(today)
    low, low_date, days = _true_low(db_session, user, account, today, start, end)
    assert low_date == _dip_day(days, today) == date(2026, 3, 25)
    assert (snap.next_month_minimum, snap.next_month_minimum_date) == (low, low_date)
    assert snap.next_month_minimum_note == f"after the {CARD} statement payment"


def test_weekly_low_includes_locked_payoff(db_session, monkeypatch):
    today = date(2026, 3, 20)
    user, account = _scenario(db_session, monkeypatch, today, date(2026, 3, 25))
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=today)
    low, low_date, _ = _true_low(db_session, user, account, today)
    bucket = next(w for w in snap.weekly_lows if w.start <= low_date <= w.end)
    assert (bucket.amount, bucket.date) == (low, low_date)
    assert bucket.note == f"after the {CARD} statement payment"
    assert "$" not in bucket.note and not any(ch.isdigit() for ch in bucket.note)


def test_safety_margin_unchanged(db_session, monkeypatch):
    today = date(2026, 3, 20)
    user, account = _scenario(db_session, monkeypatch, today, date(2026, 3, 25))
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=today)
    safety = budget_snapshot._lookahead_window(
        db_session, user.id, account.id, today, include_unbilled_card_bills=False,
    )
    # The Safety walk still keeps the locked payment out of the dip...
    assert not all(safety.locked_mask)
    assert tuple(d.projected_balance for d in safety.days) != safety.floor
    _, safety_end, _ = budget_snapshot._next_calendar_month_bounds(today)
    safety_low, _ = budget_snapshot._floor_minimum(
        safety.days, safety.floor, today, end=safety_end,
    )
    true_low, _, _ = _true_low(db_session, user, account, today)
    assert safety_low > true_low
    # ...and Safety Margin is that walk's masked floor, nothing else.
    assert snap.safety_margin == safety_low
    assert snap.lookahead_minimum == true_low


def test_no_locked_payoff_no_note(db_session, monkeypatch):
    today = date(2026, 3, 20)
    user, account = _scenario(db_session, monkeypatch, today, None, balance_due="0.00")
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=today)
    low, low_date, days = _true_low(db_session, user, account, today)
    assert not any(t.is_cc_locked for d in days for t in d.transactions)
    assert (snap.lookahead_minimum, snap.lookahead_minimum_date) == (low, low_date)
    assert snap.lookahead_minimum_note is None
    assert snap.next_month_minimum_note is None
    assert all(w.note is None for w in snap.weekly_lows)


def test_dip_card_falls_back_to_the_matched_card_without_the_prefix():
    """A locked line not named "CC Payment: {card}" names the card that
    card_matches_description finds, not the raw transaction text."""
    from types import SimpleNamespace as NS
    tx = NS(name="Sapphire autopay", is_cc_locked=True, is_actual=False,
            amount=Decimal("-100.00"), type="expense")
    day = NS(transactions=[tx])
    card = NS(name="Sapphire", last_four=None)
    assert budget_snapshot._dip_cards([day], [card]) == ["Sapphire"]
    # No match at all: the raw name is the last resort.
    assert budget_snapshot._dip_cards([day], []) == ["Sapphire autopay"]


TODAY = date(2026, 3, 20)
LATER = date(2026, 3, 16)  # no paycheck inside the 45-day lookback


def _email(db, user, snap_account=None):
    from backend.services.summary_generator import email_subject, generate_daily_summary
    out: list = []
    user.email = "reader@example.com"
    db.commit()
    html, text = generate_daily_summary(db, user, snapshot_out=out)
    return html, text, email_subject(out[0], TODAY, False)


def test_locked_dip_under_cushion_is_ok_status(db_session, monkeypatch):
    """The true low (500.00) is under the 1,000.00 cushion, above 0, and inside
    a locked dip: shown, labelled, and no alarm."""
    user, account = _scenario(db_session, monkeypatch, TODAY, date(2026, 3, 25), pay_start=LATER)
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=TODAY)
    assert Decimal("0") < snap.lookahead_minimum < snap.safety_cushion
    assert snap.lookahead_minimum_note is not None
    assert snap.lookahead_status == "ok"
    bucket = next(w for w in snap.weekly_lows if w.date == snap.lookahead_minimum_date)
    assert bucket.note is not None and bucket.status == "ok"
    _, _, subject = _email(db_session, user)
    assert "Heads up: low point ahead" not in subject


def test_locked_dip_below_zero_is_danger(db_session, monkeypatch):
    user, account = _scenario(db_session, monkeypatch, TODAY, date(2026, 3, 25), balance="1200.00", pay_start=LATER)
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=TODAY)
    assert snap.lookahead_minimum < 0
    assert snap.lookahead_minimum_note is not None
    assert snap.lookahead_status == "danger"
    bucket = next(w for w in snap.weekly_lows if w.date == snap.lookahead_minimum_date)
    assert bucket.status == "danger"


def test_unlocked_low_under_cushion_still_warns(db_session, monkeypatch):
    user, account = _scenario(db_session, monkeypatch, TODAY, None, balance_due="0.00",
                              balance="600.00", pay_start=LATER)
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=TODAY)
    assert Decimal("0") < snap.lookahead_minimum < snap.safety_cushion
    assert snap.lookahead_minimum_note is None
    assert snap.lookahead_status == "warning"


def test_explain_note_says_includes(db_session, monkeypatch):
    user, account = _scenario(db_session, monkeypatch, TODAY, date(2026, 3, 25))
    snap = compute_budget_snapshot(db_session, user, account.id, as_of=TODAY)
    for key in ("lookahead_minimum", "next_month_minimum"):
        note = snap.explain[key].rows[0].note
        if key == "next_month_minimum" and snap.next_month_minimum_note is None:
            assert "Excludes" not in note
            continue
        assert f"Includes the {CARD} statement payment" in note
        assert "Excludes" not in note
    assert "Excludes the already-scheduled card payoff" in snap.explain["safety_margin"].rows[0].note


def test_email_lowest_row_has_note(db_session, monkeypatch):
    user, account = _scenario(db_session, monkeypatch, TODAY, date(2026, 3, 25))
    html, text, _ = _email(db_session, user)
    assert f"after the {CARD} statement payment" in html
    assert f"after the {CARD} statement payment" in text


def test_two_card_dip_names_latest_card():
    from types import SimpleNamespace as NS

    def day(*txs):
        return NS(transactions=list(txs))

    def pay(name):
        return NS(name=f"CC Payment: {name}", is_cc_locked=True, is_actual=False,
                  amount=Decimal("-100.00"), type="expense")
    cards = [NS(name="Alpha", last_four=None), NS(name="Beta", last_four=None)]
    days = [day(), day(pay("Alpha")), day(), day(pay("Beta")), day()]
    assert budget_snapshot._dip_cards(days, cards) == [None, "Alpha", "Alpha", "Beta", "Beta"]
