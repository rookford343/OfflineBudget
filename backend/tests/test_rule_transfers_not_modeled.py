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


def _seed(db, *, with_rule=True, bill_start=date(2026, 1, 1)):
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
        day_of_month=15, start_date=bill_start,
    ))
    if with_rule:
        db.add(models.BufferTransferRule(
            user_id=user.id, from_account_id=savings.id, to_account_id=checking.id,
            action_threshold=Decimal("100"), target_floor=Decimal("200"),
            increment=Decimal("1000"), check_day=1,
        ))
    db.commit()
    return user, savings, checking


def _client(db, user):
    app = FastAPI()
    app.include_router(forecast_router.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def test_default_walk_has_no_rule_transfers_and_dips_below_threshold(db_session):
    user, _savings, checking = _seed(db_session)

    entries = build_forecast(db_session, user.id, checking.id, date(2026, 7, 1), date(2026, 7, 31))

    assert not any(t.is_transfer for e in entries for t in e.transactions)
    assert min(e.projected_balance for e in entries) < Decimal("100")


def test_forecast_endpoint_previews_top_up_only_when_asked(db_session):
    user, _savings, checking = _seed(db_session)
    c = _client(db_session, user)
    params = {"account_id": checking.id, "start": "2026-07-01", "end": "2026-07-31"}

    plain = c.get("/forecast", params=params).json()
    preview = c.get("/forecast", params={**params, "include_auto_transfers": "true"}).json()

    assert not any(t["is_transfer"] for e in plain for t in e["transactions"])
    assert any(t["is_transfer"] for e in preview for t in e["transactions"])
    assert min(Decimal(str(e["projected_balance"])) for e in preview) >= Decimal("100")


def test_quarters_and_multi_year_take_the_preview_flag(db_session):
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


def test_risk_suggestion_is_the_rules_first_top_up(db_session):
    # The bill starts tomorrow so no earlier month of the year (which has no
    # recorded history in this fixture) feeds the rule's running total.
    user, savings, checking = _seed(db_session, bill_start=date.today() + timedelta(days=1))
    c = _client(db_session, user)

    body = c.get("/forecast/risk", params={"account_id": checking.id, "days": 90}).json()

    assert body["transfer_triggered"] is False
    assert body["suggested_transfer_amount"] is not None
    assert Decimal(str(body["suggested_transfer_amount"])) == Decimal("3000.00")
    assert body["suggested_transfer_from_account_id"] == savings.id
    suggested = date.fromisoformat(body["suggested_transfer_date"])
    assert suggested >= date.today()
    assert suggested.day == 1 or suggested == date.today()
    assert body["suggested_transfer_already_planned"] is False


def test_accepting_the_suggestion_moves_it_to_a_later_month(db_session):
    user, savings, checking = _seed(db_session, bill_start=date.today() + timedelta(days=1))
    c = _client(db_session, user)
    first = c.get("/forecast/risk", params={"account_id": checking.id, "days": 90}).json()
    first_date = date.fromisoformat(first["suggested_transfer_date"])

    db_session.add(models.PlannedTransfer(
        user_id=user.id, from_account_id=savings.id, to_account_id=checking.id,
        amount=Decimal(str(first["suggested_transfer_amount"])), target_date=first_date,
    ))
    db_session.commit()
    after = c.get("/forecast/risk", params={"account_id": checking.id, "days": 90}).json()

    assert after["suggested_transfer_date"] is None or \
        date.fromisoformat(after["suggested_transfer_date"]) > first_date


def test_safety_margin_ignores_the_rule(db_session):
    with_rule_user, _s, with_rule_checking = _seed(
        db_session, bill_start=date.today() + timedelta(days=1),
    )
    with_rule = compute_budget_snapshot(db_session, with_rule_user, with_rule_checking.id)

    db_session.query(models.BufferTransferRule).delete()
    db_session.commit()
    without_rule = compute_budget_snapshot(db_session, with_rule_user, with_rule_checking.id)

    assert with_rule.safety_margin == without_rule.safety_margin
    assert with_rule.lookahead_minimum == without_rule.lookahead_minimum
