"""Calc v23: the Checking level rule only suggests; nothing counts it until accepted.

Invented figures only. The rule's top-ups and sweeps stay out of every walk the
numbers read; the Forecast tab can preview them with include_auto_transfers, and
the risk banner offers the rule's next top-up as a suggestion to accept.
"""
from datetime import date, timedelta
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import models
from backend.dependencies import get_current_user, get_db
from backend.routers import forecast as forecast_router
from backend.services.budget_snapshot import compute_budget_snapshot
from backend.services.forecast_engine import build_forecast


def _pin_today(monkeypatch, fixed: date) -> None:
    """Pin every "today" the walks, snapshot and risk route read."""
    class _FixedDate(date):
        @classmethod
        def today(cls):
            return fixed
    for module in (
        "backend.services.forecast_engine",
        "backend.services.card_payment_model",
        "backend.services.budget_snapshot",
    ):
        monkeypatch.setattr(f"{module}.date", _FixedDate)
    monkeypatch.setattr(forecast_router, "_today", lambda: fixed)


def _seed(db, *, with_rule=True, bill_start=date(2026, 1, 1), bill_day=15, check_day=1,
          anchor_on=None):
    user = models.User(username="rt", hashed_password="x", display_name="RT")
    db.add(user)
    db.flush()
    savings = models.Account(user_id=user.id, name="Savings", type=models.AccountType.savings,
                             current_balance=Decimal("10000.00"))
    checking = models.Account(user_id=user.id, name="Main Checking", type=models.AccountType.checking,
                              current_balance=Decimal("500.00"))
    db.add_all([savings, checking])
    db.flush()
    db.add(models.RecurringItem(
        user_id=user.id, account_id=checking.id, name="Big Bill", amount=Decimal("3125.00"),
        type=models.RecurringType.expense, frequency=models.RecurringFrequency.monthly,
        day_of_month=bill_day, start_date=bill_start,
    ))
    if with_rule:
        db.add(models.BufferTransferRule(
            user_id=user.id, from_account_id=savings.id, to_account_id=checking.id,
            action_threshold=Decimal("100"), target_floor=Decimal("200"),
            increment=Decimal("1000"), check_day=check_day,
        ))
    if anchor_on is not None:
        # Typed balance for that day: bills before it never double-count out of
        # a walk that reaches back past today, so today's balance is exactly 500.
        db.add(models.ForecastDayCheckpoint(
            user_id=user.id, account_id=checking.id, date=anchor_on,
            actual_balance=Decimal("500.00"), note="manual",
        ))
    db.commit()
    return user, savings, checking


def _client(db, user):
    app = FastAPI()
    app.include_router(forecast_router.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def test_default_walk_has_no_rule_transfers_and_dips_below_threshold(db_session, monkeypatch):
    _pin_today(monkeypatch, date(2026, 6, 20))
    user, _savings, checking = _seed(db_session)

    entries = build_forecast(db_session, user.id, checking.id, date(2026, 7, 1), date(2026, 7, 31))

    assert not any(t.is_transfer for e in entries for t in e.transactions)
    assert min(e.projected_balance for e in entries) < Decimal("100")


def test_forecast_endpoint_previews_top_up_only_when_asked(db_session, monkeypatch):
    _pin_today(monkeypatch, date(2026, 6, 20))
    user, _savings, checking = _seed(db_session)
    c = _client(db_session, user)
    params = {"account_id": checking.id, "start": "2026-07-01", "end": "2026-07-31"}

    plain = c.get("/forecast", params=params).json()
    preview = c.get("/forecast", params={**params, "include_auto_transfers": "true"}).json()

    assert not any(t["is_transfer"] for e in plain for t in e["transactions"])
    assert any(t["is_transfer"] for e in preview for t in e["transactions"])
    assert min(Decimal(str(e["projected_balance"])) for e in preview) >= Decimal("100")


def test_quarters_and_multi_year_take_the_preview_flag(db_session, monkeypatch):
    _pin_today(monkeypatch, date(2026, 1, 2))
    user, _savings, checking = _seed(db_session)
    c = _client(db_session, user)
    base = {"account_id": checking.id}

    q_plain = c.get("/forecast/quarters", params={**base, "year": 2026}).json()
    q_prev = c.get("/forecast/quarters", params={**base, "year": 2026, "include_auto_transfers": "true"}).json()
    m_plain = c.get("/forecast/multi-year", params={**base, "start_year": 2026, "years": 1}).json()
    m_prev = c.get("/forecast/multi-year", params={**base, "start_year": 2026, "years": 1,
                                                    "include_auto_transfers": "true"}).json()

    assert q_plain != q_prev
    assert m_plain != m_prev
    assert q_plain == m_plain


def _risk(c, checking, days=90):
    return c.get("/forecast/risk", params={"account_id": checking.id, "days": days}).json()


def test_risk_suggestion_is_the_rules_first_top_up(db_session, monkeypatch):
    today = date(2026, 6, 20)
    _pin_today(monkeypatch, today)
    user, savings, checking = _seed(db_session, bill_start=today + timedelta(days=1))
    body = _risk(_client(db_session, user), checking)

    assert body["transfer_triggered"] is False
    assert Decimal(str(body["suggested_transfer_amount"])) == Decimal("3000.00")
    assert body["suggested_transfer_from_account_id"] == savings.id
    # The bill (Jun 15 passed, next Jul 15) dips in the month after today's
    # stretch, so the first top-up is the Jul 1 check day.
    assert date.fromisoformat(body["suggested_transfer_date"]) == date(2026, 7, 1)
    assert body["suggested_transfer_already_planned"] is False


def test_accepting_the_suggestion_moves_it_to_next_months_check_day(db_session, monkeypatch):
    today = date(2026, 6, 20)
    _pin_today(monkeypatch, today)
    user, savings, checking = _seed(db_session, bill_day=25, anchor_on=today - timedelta(days=1))
    c = _client(db_session, user)
    first = _risk(c, checking)
    assert date.fromisoformat(first["suggested_transfer_date"]) == today
    assert Decimal(str(first["suggested_transfer_amount"])) == Decimal("3000.00")

    db_session.add(models.PlannedTransfer(
        user_id=user.id, from_account_id=savings.id, to_account_id=checking.id,
        amount=Decimal(str(first["suggested_transfer_amount"])),
        target_date=date.fromisoformat(first["suggested_transfer_date"]),
    ))
    db_session.commit()
    after = _risk(c, checking)

    assert date.fromisoformat(after["suggested_transfer_date"]) == date(2026, 7, 1)
    assert Decimal(str(after["suggested_transfer_amount"])) == Decimal("3000.00")
    assert after["suggested_transfer_already_planned"] is False
    assert after["suggested_transfer_from_account_id"] == savings.id


def test_dip_later_this_month_after_the_check_day_is_covered_today(db_session, monkeypatch):
    # Today Dec 28, check day the 1st, bill Dec 30 overdrafts: the top-up is
    # dated today, not the Jan 1 check day that comes after the bill.
    today = date(2026, 12, 28)
    _pin_today(monkeypatch, today)
    user, savings, checking = _seed(
        db_session, bill_start=date(2026, 12, 1), bill_day=30, check_day=1, anchor_on=today - timedelta(days=1),
    )
    body = _risk(_client(db_session, user), checking)

    assert date.fromisoformat(body["suggested_transfer_date"]) == today
    # 500 - 3125 = -2625 on Dec 30; up to 200 is 2825, so three whole steps.
    assert Decimal(str(body["suggested_transfer_amount"])) == Decimal("3000.00")
    assert body["suggested_transfer_from_account_id"] == savings.id


def test_past_months_never_shrink_the_suggestion_and_preview_agrees(db_session, monkeypatch):
    # A bill every month since January: the earlier months' dips never
    # happened as top-ups, so they must not feed the running total. Banner
    # (anchored in December) and preview (a January window) show one top-up.
    today = date(2026, 12, 28)
    _pin_today(monkeypatch, today)
    user, _savings, checking = _seed(db_session, bill_start=date(2026, 1, 1), bill_day=15, anchor_on=today - timedelta(days=1))
    c = _client(db_session, user)

    body = _risk(c, checking)
    preview = c.get("/forecast", params={
        "account_id": checking.id, "start": "2027-01-01", "end": "2027-01-31",
        "include_auto_transfers": "true",
    }).json()
    jan_transfers = [
        (e["date"], Decimal(str(t["amount"])))
        for e in preview for t in e["transactions"] if t["is_transfer"]
    ]

    assert date.fromisoformat(body["suggested_transfer_date"]) == date(2027, 1, 1)
    assert Decimal(str(body["suggested_transfer_amount"])) == Decimal("3000.00")
    assert jan_transfers == [("2027-01-01", Decimal("3000.00"))]


def test_preview_walk_that_starts_in_the_past_has_no_rule_transfers_before_today(db_session, monkeypatch):
    today = date(2026, 12, 28)
    _pin_today(monkeypatch, today)
    user, _savings, checking = _seed(db_session, bill_start=date(2026, 1, 1), bill_day=15, anchor_on=today - timedelta(days=1))
    c = _client(db_session, user)

    preview = c.get("/forecast", params={
        "account_id": checking.id, "start": "2026-01-01", "end": "2027-01-31",
        "include_auto_transfers": "true",
    }).json()

    dates = [e["date"] for e in preview for t in e["transactions"] if t["is_transfer"]]
    assert dates == ["2027-01-01"]


def test_safety_margin_ignores_the_rule(db_session, monkeypatch):
    _pin_today(monkeypatch, date(2026, 6, 20))
    with_rule_user, _s, with_rule_checking = _seed(
        db_session, bill_start=date(2026, 6, 21),
    )
    with_rule = compute_budget_snapshot(db_session, with_rule_user, with_rule_checking.id)

    db_session.query(models.BufferTransferRule).delete()
    db_session.commit()
    without_rule = compute_budget_snapshot(db_session, with_rule_user, with_rule_checking.id)

    assert with_rule.safety_margin == without_rule.safety_margin
    assert with_rule.lookahead_minimum == without_rule.lookahead_minimum


def test_scenario_and_combined_savings_lines_take_the_preview_flag(db_session, monkeypatch):
    _pin_today(monkeypatch, date(2026, 1, 2))
    user, _savings, checking = _seed(db_session)
    c = _client(db_session, user)
    body = {"account_id": checking.id, "year": 2026}

    plain = c.post("/forecast/quarters-scenario", json=body).json()
    prev = c.post("/forecast/quarters-scenario", json={**body, "include_auto_transfers": True}).json()
    baseline_prev = c.get("/forecast/quarters", params={**body, "include_auto_transfers": "true"}).json()
    sav_plain = c.get("/forecast/combined-savings", params={"year": 2026, "years": 1}).json()
    sav_prev = c.get("/forecast/combined-savings",
                     params={"year": 2026, "years": 1, "include_auto_transfers": "true"}).json()

    assert plain != prev
    assert prev == baseline_prev
    assert sav_plain != sav_prev


def _accept(db, user, savings, checking, body):
    db.add(models.PlannedTransfer(
        user_id=user.id, from_account_id=savings.id, to_account_id=checking.id,
        amount=Decimal(str(body["suggested_transfer_amount"])),
        target_date=date.fromisoformat(body["suggested_transfer_date"]),
    ))
    db.commit()


def test_checkpoint_today_dates_the_suggestion_tomorrow_and_accepting_it_sticks(db_session, monkeypatch):
    # A checkpoint on today overwrites the day's balance, so a transfer dated
    # today would vanish from the walk and be suggested again.
    today = date(2026, 6, 20)
    _pin_today(monkeypatch, today)
    user, savings, checking = _seed(db_session, bill_day=25, anchor_on=today)
    c = _client(db_session, user)

    first = _risk(c, checking)
    assert date.fromisoformat(first["suggested_transfer_date"]) == today + timedelta(days=1)
    assert Decimal(str(first["suggested_transfer_amount"])) == Decimal("3000.00")

    _accept(db_session, user, savings, checking, first)
    after = _risk(c, checking)

    assert date.fromisoformat(after["suggested_transfer_date"]) == date(2026, 7, 1)
    assert after["suggested_transfer_already_planned"] is False


def test_no_checkpoint_today_still_dates_the_suggestion_today(db_session, monkeypatch):
    today = date(2026, 6, 20)
    _pin_today(monkeypatch, today)
    user, _savings, checking = _seed(db_session, bill_day=25, anchor_on=today - timedelta(days=1))

    body = _risk(_client(db_session, user), checking)

    assert date.fromisoformat(body["suggested_transfer_date"]) == today


def test_tomorrow_that_is_the_check_day_is_just_that_check_day(db_session, monkeypatch):
    today = date(2026, 6, 30)
    _pin_today(monkeypatch, today)
    user, savings, checking = _seed(db_session, bill_day=15, anchor_on=today)
    c = _client(db_session, user)

    body = _risk(c, checking)
    assert date.fromisoformat(body["suggested_transfer_date"]) == date(2026, 7, 1)
    _accept(db_session, user, savings, checking, body)
    assert date.fromisoformat(_risk(c, checking)["suggested_transfer_date"]) == date(2026, 8, 1)


def test_fallback_suggest_transfer_is_tomorrow_when_today_is_anchored(db_session, monkeypatch):
    from backend.services.forecast_engine import suggest_transfer
    today = date(2026, 6, 20)
    _pin_today(monkeypatch, today)
    user, _savings, checking = _seed(db_session, with_rule=False, bill_day=25, anchor_on=today)
    risk = {"at_risk": True, "date": date(2026, 6, 25), "amount": Decimal("-2625"),
            "threshold": Decimal("1000")}
    entries = build_forecast(db_session, user.id, checking.id, today, date(2026, 7, 31))

    anchored = suggest_transfer(db_session, user, checking.id, risk, entries)
    db_session.query(models.ForecastDayCheckpoint).delete()
    db_session.commit()
    plain = suggest_transfer(db_session, user, checking.id, risk, entries)

    assert anchored["date"] == today + timedelta(days=1)
    assert plain["date"] == today
