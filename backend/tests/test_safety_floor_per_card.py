"""Safety Margin's floor hides only the locked card payment, not the whole day
(Calculation changelog v22). Synthetic cards and amounts only.

Before v22 the floor skipped every day from a locked card payoff to the next
income day. Two cards due the same day (one locked, one still an estimate)
lost the estimate with the day. Now a day inside that stretch counts as its
balance plus the locked payoff amounts that started or joined the dip; every
other line on the day still counts.

Today is pinned to 2026-03-26. Scenario A ("same day"): Alpha's payment on
4/25 is locked ($4,000.00), Beta's same-day payment is an estimate
($6,600.00), checking is $20,000.00 with $3,000.00 paychecks on the 1st and
15th. The 4/25 balance is $15,400.00; with Alpha's locked payment added back
it is $19,400.00, below today's $20,000.00, so it is the floor.
"""
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from backend import models
from backend.routers import forecast as forecast_router
from backend.schemas import ForecastTransaction
from backend.services import budget_snapshot
from backend.services.budget_snapshot import compute_budget_snapshot
from backend.services.explain import replay
from backend.services.forecast_engine import build_forecast
from backend.services.forecast_walk import (
    floor_balances, floor_entries, locked_payoff_in_balance, standard_walk, walk_risk,
)
from backend.services.summary_generator import generate_weekly_digest

TODAY = date(2026, 3, 26)


def _freeze(monkeypatch, today=TODAY):
    class _FixedDate(date):
        @classmethod
        def today(cls):
            return today
    for mod in ("forecast_engine", "budget_snapshot", "summary_generator"):
        monkeypatch.setattr(f"backend.services.{mod}.date", _FixedDate)
    monkeypatch.setattr(forecast_router, "_today", lambda: today)


def _setup(db, monkeypatch, *, cards, paychecks, balance="20000.00", bills=()):
    """cards: (name, statement_day, due_day, balance_due, next_payment_date,
    monthly_spend_estimate). paychecks: (day_of_month, amount) pairs. bills:
    (name, amount, day_of_month) ordinary expenses."""
    _freeze(monkeypatch)
    user = models.User(username="floorcard", hashed_password="x", display_name="F")
    db.add(user)
    db.flush()
    acct = models.Account(
        user_id=user.id, name="Checking", type=models.AccountType.checking,
        current_balance=Decimal(balance),
    )
    db.add(acct)
    db.flush()
    for name, stmt, due, owed, pay_date, spend in cards:
        db.add(models.CreditCard(
            user_id=user.id, name=name, credit_limit=Decimal("20000.00"),
            statement_day=stmt, due_day=due, is_active=True,
            current_balance=Decimal(owed), balance_due=Decimal(owed),
            pending_charges=Decimal("0"), next_payment_date=pay_date,
            monthly_spend_estimate=Decimal(spend),
        ))
    for day, amount in paychecks:
        db.add(models.RecurringItem(
            user_id=user.id, account_id=acct.id, name=f"Paycheck {day}",
            amount=Decimal(amount), type=models.RecurringType.income,
            frequency=models.RecurringFrequency.monthly, day_of_month=day,
            start_date=TODAY,
        ))
    for name, amount, day in bills:
        db.add(models.RecurringItem(
            user_id=user.id, account_id=acct.id, name=name,
            amount=Decimal(amount), type=models.RecurringType.expense,
            frequency=models.RecurringFrequency.monthly, day_of_month=day,
            start_date=TODAY,
        ))
    db.commit()
    return user, acct


def _two_cards_same_day(db, monkeypatch):
    return _setup(
        db, monkeypatch,
        cards=[
            ("Alpha Card", 28, 25, "4000.00", date(2026, 4, 25), "1.00"),   # locked
            ("Beta Card", 28, 25, "0.00", None, "6600.00"),                 # estimate
        ],
        paychecks=[(1, "3000.00"), (15, "3000.00")],
    )


def _safety_floor(db, user, acct):
    """(amount, date) of the Safety floor over the Safety window, as the
    snapshot reads it: today through the open statement's payoff."""
    window = budget_snapshot._lookahead_window(
        db, user.id, acct.id, TODAY, include_unbilled_card_bills=False,
    )
    cards = db.query(models.CreditCard).filter(models.CreditCard.user_id == user.id).all()
    end = budget_snapshot._safety_cycle(cards, TODAY).payoff_date
    return budget_snapshot._floor_minimum(window.days, window.floor, TODAY, end=end)


# ── 1. two cards due the same day ─────────────────────────────────────────

def test_second_cards_estimate_counts_on_a_locked_cards_payoff_day(db_session, monkeypatch):
    user, acct = _two_cards_same_day(db_session, monkeypatch)
    days = build_forecast(db_session, user.id, acct.id, TODAY - timedelta(days=45),
                          date(2026, 5, 10), include_unbilled_card_bills=False)
    apr25 = next(d for d in days if d.date == date(2026, 4, 25))
    assert sorted(t.amount for t in apr25.transactions) == [Decimal("-6600.00"), Decimal("-4000.00")]
    assert any(t.is_cc_locked for t in apr25.transactions)
    assert any(t.is_cc_payment and not t.is_cc_locked for t in apr25.transactions)

    assert _safety_floor(db_session, user, acct) == (Decimal("19400.00"), date(2026, 4, 25))

    snap = compute_budget_snapshot(db_session, user, acct.id, as_of=TODAY)
    assert snap.safety_margin == Decimal("19400.00")
    # The walk's true balance that day is untouched: after both payments.
    assert apr25.projected_balance == Decimal("15400.00")


# ── 2. one card, locked payoff, no other lines ────────────────────────────

def test_single_locked_card_dip_is_still_not_the_floor(db_session, monkeypatch):
    # Alpha closes 3/10 and is due 4/5: $4,000.00 locked on 4/5, dip to the 4/15
    # paycheck. Beta only sets the window's end (4/25) and costs $1.00.
    user, acct = _setup(
        db_session, monkeypatch,
        cards=[
            ("Alpha Card", 10, 5, "4000.00", date(2026, 4, 5), "1.00"),
            ("Beta Card", 28, 25, "0.00", None, "1.00"),
        ],
        paychecks=[(15, "8000.00")],
    )
    low, low_date = _safety_floor(db_session, user, acct)
    snap = compute_budget_snapshot(db_session, user, acct.id, as_of=TODAY)
    # The true dip ($16,000.00 on 4/5) is shown as the displayed low, not the floor.
    assert snap.lookahead_minimum == Decimal("16000.00")
    assert snap.lookahead_minimum_date == date(2026, 4, 5)
    assert low > Decimal("16000.00")
    assert not (date(2026, 4, 5) <= low_date < date(2026, 4, 15))
    assert snap.safety_margin == low


# ── 3. an ordinary bill inside the dip now counts ─────────────────────────

def test_ordinary_bill_inside_a_locked_dip_counts(db_session, monkeypatch):
    user, acct = _setup(
        db_session, monkeypatch,
        cards=[
            ("Alpha Card", 10, 5, "4000.00", date(2026, 4, 5), "1.00"),
            ("Beta Card", 28, 25, "0.00", None, "1.00"),
        ],
        paychecks=[(15, "8000.00")],
        bills=[("Roof repair", "6000.00", 10)],
    )
    # 4/10: balance $10,000.00 after the bill and Alpha's payment; Alpha added
    # back it is $14,000.00 and nothing else in the window is lower.
    assert _safety_floor(db_session, user, acct) == (Decimal("14000.00"), date(2026, 4, 10))
    snap = compute_budget_snapshot(db_session, user, acct.id, as_of=TODAY)
    assert snap.safety_margin == Decimal("14000.00")


# ── 4. a real payoff or a payment in transit starts the add-back ──────────

CARD = SimpleNamespace(name="Alpha Card", last_four=None)


def _line(name, amount, *, actual=False, locked=False, kind="expense"):
    return ForecastTransaction(
        name=name, amount=Decimal(amount), type=kind, category_name=None,
        is_actual=actual, is_cc_locked=locked, is_cc_payment=actual or locked,
    )


def _day(d, balance, *lines):
    return SimpleNamespace(date=d, projected_balance=Decimal(balance), transactions=list(lines))


def _dip_walk(payoff_line):
    """10,000 -> payoff of 4,000 (balance 6,000) -> a 1,500 bill the next day
    (4,500) -> paycheck of 5,000 (9,500)."""
    return [
        _day(date(2026, 4, 1), "10000"),
        _day(date(2026, 4, 2), "6000", payoff_line),
        _day(date(2026, 4, 3), "4500", _line("Bill", "-1500")),
        _day(date(2026, 4, 4), "9500", _line("Paycheck", "5000", kind="income")),
    ]


def test_locked_projected_line_adds_back_only_its_amount():
    days = _dip_walk(_line("CC Payment: Alpha Card", "-4000", locked=True))
    assert floor_balances(days, [CARD]) == [
        Decimal("10000"), Decimal("10000"), Decimal("8500"), Decimal("9500"),
    ]


def test_real_actual_payoff_starts_the_add_back():
    days = _dip_walk(_line("ALPHA CARD AUTOPAY", "-4000", actual=True))
    assert floor_balances(days, [CARD])[1:3] == [Decimal("10000"), Decimal("8500")]


def test_payment_in_transit_line_starts_the_add_back():
    days = _dip_walk(_line("Payment in transit: Alpha Card", "-4000", actual=True))
    assert floor_balances(days, [CARD])[1:3] == [Decimal("10000"), Decimal("8500")]


def test_actual_debit_for_another_merchant_is_not_a_payoff():
    days = _dip_walk(_line("HARDWARE STORE", "-4000", actual=True))
    assert floor_balances(days, [CARD]) == [d.projected_balance for d in days]


def test_a_second_locked_payment_joins_the_dip():
    days = [
        _day(date(2026, 4, 1), "10000"),
        _day(date(2026, 4, 2), "7000", _line("CC Payment: Alpha Card", "-3000", locked=True)),
        _day(date(2026, 4, 3), "4000", _line("CC Payment: Beta Card", "-3000", locked=True)),
    ]
    assert floor_balances(days, [CARD])[1:] == [Decimal("10000"), Decimal("10000")]


def test_estimate_on_the_payoff_day_stays_in_the_candidate():
    days = [
        _day(date(2026, 4, 1), "10000"),
        _day(date(2026, 4, 2), "1400", _line("CC Payment: Alpha Card", "-4000", locked=True),
             _line("CC Estimate: Beta Card", "-4600", kind="expense")),
    ]
    assert floor_balances(days, [CARD])[1] == Decimal("5400")


def test_holder_payoff_is_in_the_balance_only_after_an_income_day():
    days = _dip_walk(_line("CC Payment: Alpha Card", "-4000", locked=True))
    payoff, bill, pay = date(2026, 4, 2), date(2026, 4, 3), date(2026, 4, 4)
    assert locked_payoff_in_balance(days, payoff, payoff) is False
    assert locked_payoff_in_balance(days, payoff, bill) is False
    assert locked_payoff_in_balance(days, payoff, pay) is True


# ── 5. the risk banner and digest read the same floor ─────────────────────

def test_risk_banner_and_digest_agree_with_safety_margin(db_session, monkeypatch):
    user, acct = _two_cards_same_day(db_session, monkeypatch)
    floor, floor_date = _safety_floor(db_session, user, acct)
    assert (floor, floor_date) == (Decimal("19400.00"), date(2026, 4, 25))

    walk = standard_walk(db_session, user.id, acct.id, TODAY, TODAY + timedelta(days=30))
    entries = floor_entries(db_session, user.id, walk, TODAY)
    real_on_floor_day = next(e.projected_balance for e in walk if e.date == floor_date)
    assert min(e.projected_balance for e in entries) == floor

    # A cushion just above the floor flags exactly the floor day; the amount is
    # that day's real walk balance (see test 6).
    user.safety_cushion = floor + Decimal("0.01")
    db_session.commit()
    risk, status = walk_risk(db_session, user.id, walk, TODAY, user.safety_cushion)
    assert (risk["at_risk"], risk["date"], risk["amount"], status) == (
        True, floor_date, real_on_floor_day, "warning")
    via_router = forecast_router.get_forecast_risk(
        account_id=acct.id, days=30, db=db_session, user=user)
    assert (via_router.date, via_router.amount, via_router.status) == (floor_date, real_on_floor_day, "warning")
    digest = generate_weekly_digest(db_session, user, acct.id)
    assert (digest.risk.date, digest.risk.amount, digest.risk.status) == (floor_date, real_on_floor_day, "warning")

    # A cushion at the floor does not flag it.
    user.safety_cushion = floor
    db_session.commit()
    risk, status = walk_risk(db_session, user.id, walk, TODAY, user.safety_cushion)
    assert risk["at_risk"] is False and status == "ok"


# ── 6. real balances are reported, the locked payment is its own row ──────

def test_risk_amount_is_the_walks_real_balance_inside_a_locked_dip(db_session, monkeypatch):
    user, acct = _two_cards_same_day(db_session, monkeypatch)
    floor, floor_date = _safety_floor(db_session, user, acct)
    walk = standard_walk(db_session, user.id, acct.id, TODAY, TODAY + timedelta(days=30))
    real = next(e.projected_balance for e in walk if e.date == floor_date)
    assert real < floor  # the day sits inside the locked dip

    user.safety_cushion = floor + Decimal("0.01")
    db_session.commit()
    risk, _ = walk_risk(db_session, user.id, walk, TODAY, user.safety_cushion)
    assert (risk["date"], risk["amount"]) == (floor_date, real)
    via_router = forecast_router.get_forecast_risk(
        account_id=acct.id, days=30, db=db_session, user=user)
    assert (via_router.date, via_router.amount) == (floor_date, real)
    digest = generate_weekly_digest(db_session, user, acct.id)
    assert (digest.risk.date, digest.risk.amount) == (floor_date, real)


def test_safety_margin_panel_rows_sum_to_the_safety_low(db_session, monkeypatch):
    user, acct = _two_cards_same_day(db_session, monkeypatch)
    floor, floor_date = _safety_floor(db_session, user, acct)
    window = budget_snapshot._lookahead_window(
        db_session, user.id, acct.id, TODAY, include_unbilled_card_bills=False)
    real = next(d.projected_balance for d in window.days if d.date == floor_date)

    snap = compute_budget_snapshot(db_session, user, acct.id, as_of=TODAY)
    rows = snap.explain["safety_margin"].rows
    assert rows[0].op == "start" and rows[0].label == "Bank balance"
    ladder = [r for r in rows if r.op in ("start",) or r.label in (
        "Forecast adjustments to today", "Money in", "Bills", "Card payments", "Other planned")]
    ladder_low = ladder[0].amount
    for r in ladder[1:]:
        ladder_low += r.amount if r.op == "add" else -r.amount
    assert ladder_low == real
    added = [r for r in rows if r.op == "add" and r.label.startswith("Locked ")]
    assert [r.label for r in added] == ["Locked Alpha Card payment added back"]
    assert added[0].amount == Decimal("4000.00")
    # start + locked add-backs is exactly the floor Safety Margin used.
    assert ladder_low + sum((r.amount for r in added), Decimal("0")) == floor
    assert replay(snap.explain["safety_margin"]) == snap.safety_margin
