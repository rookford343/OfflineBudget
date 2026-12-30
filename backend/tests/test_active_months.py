"""Seasonal recurring bills: RecurringItem.active_months.

A lawn-care bill charged monthly April-November, nothing December-March, every
year. active_months is a comma-separated string of month numbers ("4,5,...,11");
NULL means every month. The ONE enforcement point is
forecast_engine._matches_schedule, so every consumer that asks "does this item
fire on this date" (forecast walk, month base, card cycle estimate, matchers)
honours it without its own copy of the rule.

All names and figures are invented.
"""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import models
from backend.dependencies import get_current_user, get_db
from backend.routers import recurring as recurring_router_module
from backend.services.forecast_engine import _fires_on, _matches_schedule, build_forecast
from backend.tests.test_forecast_spreadsheet_gaps_20260814 import _card, _checking, _named, _user

SEASON = "4,5,6,7,8,9,10,11"
D = Decimal


def _lawn(db, user, account, *, day=15, active_months=SEASON, **kw):
    item = models.RecurringItem(
        user_id=user.id, account_id=account.id, name="Lawn Care", amount=D("60.00"),
        type=models.RecurringType.expense, frequency=models.RecurringFrequency.monthly,
        day_of_month=day, start_date=date(2023, 1, 1), active_months=active_months, **kw,
    )
    db.add(item)
    db.flush()
    return item


def test_matches_schedule_false_off_month_true_on_month(db_session):
    user = _user(db_session)
    account = _checking(db_session, user)
    item = _lawn(db_session, user, account)
    assert _matches_schedule(item, date(2026, 4, 15)) is True
    assert _matches_schedule(item, date(2026, 11, 15)) is True
    for month in (12, 1, 2, 3):
        d = date(2026 if month == 12 else 2027, month, 15)
        assert _matches_schedule(item, d) is False
        assert _fires_on(item, d) is False


def test_null_active_months_fires_every_month(db_session):
    user = _user(db_session)
    account = _checking(db_session, user)
    item = _lawn(db_session, user, account, active_months=None)
    assert all(_fires_on(item, date(2026, m, 15)) for m in range(1, 13))


def test_active_months_also_restricts_quarterly_and_yearly(db_session):
    user = _user(db_session)
    account = _checking(db_session, user)
    quarterly = _lawn(db_session, user, account, active_months="1,4,7")
    quarterly.frequency = models.RecurringFrequency.quarterly
    quarterly.month_of_year = 1  # Jan/Apr/Jul/Oct
    assert [m for m in range(1, 13) if _fires_on(quarterly, date(2026, m, 15))] == [1, 4, 7]

    yearly = _lawn(db_session, user, account, active_months="6")
    yearly.frequency = models.RecurringFrequency.yearly
    yearly.month_of_year = 7  # fires only in July, but July is off
    assert not any(_fires_on(yearly, date(2026, m, 15)) for m in range(1, 13))


def test_weekly_item_is_restricted_too(db_session):
    user = _user(db_session)
    account = _checking(db_session, user)
    item = _lawn(db_session, user, account, active_months="6")
    item.frequency = models.RecurringFrequency.weekly
    item.start_date = date(2026, 5, 4)
    assert _fires_on(item, date(2026, 6, 1))
    assert not _fires_on(item, date(2026, 7, 6))


def test_forecast_walk_has_no_winter_occurrence(db_session):
    user = _user(db_session)
    account = _checking(db_session, user)
    _lawn(db_session, user, account)
    db_session.commit()
    entries = build_forecast(db_session, user.id, account.id, date(2026, 11, 1), date(2027, 12, 31))
    months = sorted({(d.year, d.month) for d, _ in _named(entries, "Lawn Care")})
    expected = [(2026, 11)] + [(2027, m) for m in range(4, 12)]
    assert months == expected


def test_weekend_shift_at_season_edge_uses_the_natural_date(db_session):
    """Nov 30 2024 is a Saturday: the season's last occurrence still posts on
    Friday Nov 29. Dec 1 2024 is a Sunday: a winter-only item due the 1st
    still posts on Friday Nov 29 (the due date, not the posting date, is
    what the season is about)."""
    user = _user(db_session)
    account = _checking(db_session, user)
    _lawn(db_session, user, account, day=30)
    winter = _lawn(db_session, user, account, day=1, active_months="12,1,2,3")
    winter.name = "Snow Plow"
    db_session.commit()
    entries = build_forecast(db_session, user.id, account.id, date(2024, 11, 1), date(2024, 12, 31))
    assert [d for d, _ in _named(entries, "Lawn Care")] == [date(2024, 11, 29)]
    assert [d for d, _ in _named(entries, "Snow Plow")] == [date(2024, 11, 29)]


def test_month_base_excludes_off_month_bill(db_session):
    from backend.services.month_base import build_month_base
    user = _user(db_session)
    account = _checking(db_session, user)
    _lawn(db_session, user, account)
    db_session.commit()
    jan = build_month_base(db_session, user, 2027, 1)
    assert [b.name for b in jan.monthly_bills] == []
    assert jan.expense_total == D("0")
    may = build_month_base(db_session, user, 2027, 5)
    assert [b.name for b in may.monthly_bills] == ["Lawn Care"]


def test_card_cycle_estimate_excludes_off_month_card_bill(db_session, monkeypatch):
    from backend.tests.test_card_payment_model import _card_bill_setup, _cycle_subs
    as_of, user, account, card, item = _card_bill_setup(db_session, monkeypatch)
    db_session.add(models.RecurringItem(  # year-round, keeps a cycle estimate alive
        user_id=user.id, account_id=account.id, card_id=card.id, name="Phone",
        amount=D("10.00"), type=models.RecurringType.expense,
        frequency=models.RecurringFrequency.monthly, day_of_month=12,
        start_date=date(2026, 1, 1),
    ))
    db_session.commit()
    assert _cycle_subs(db_session, user, account, as_of)[1] == D("70.00")
    item.active_months = "4,5,6,7,8,9,10"  # November is off
    db_session.commit()
    assert _cycle_subs(db_session, user, account, as_of)[1] == D("10.00")


def test_card_subscription_fallback_excludes_off_month_bill(db_session, monkeypatch):
    from backend.services.card_payment_model import _card_subscription_charges
    user = _user(db_session)
    account = _checking(db_session, user)
    card = _card(db_session, user)
    item = _lawn(db_session, user, account, card_id=card.id)
    charges = _card_subscription_charges([item], date(2027, 1, 1), date(2027, 3, 31))
    assert {d.month for d in charges} <= {11}  # only the look-back to Nov 2026
    assert not [d for d in charges if d >= date(2027, 1, 1)]


def test_upcoming_bills_skip_off_month(db_session):
    from backend.services.summary_generator import _next_fire_date
    user = _user(db_session)
    account = _checking(db_session, user)
    item = _lawn(db_session, user, account)
    assert _next_fire_date(item, date(2027, 1, 10), 10) is None
    assert _next_fire_date(item, date(2027, 4, 10), 10) == date(2027, 4, 15)


def test_floating_month_matcher_respects_season(db_session):
    from backend.services.recurring_schedule import _fires_in_month
    user = _user(db_session)
    account = _checking(db_session, user)
    item = _lawn(db_session, user, account, is_floating=True)
    assert _fires_in_month(item, 2027, 1) is False
    assert _fires_in_month(item, 2027, 6) is True


def test_bills_to_confirm_skips_off_month_due_date(db_session):
    from backend.services.bill_prompts import bills_to_confirm
    user = _user(db_session)
    account = _checking(db_session, user)
    _lawn(db_session, user, account, day=20, statement_day=10)
    db_session.commit()
    assert bills_to_confirm(db_session, user.id, date(2027, 1, 12)) == []
    assert len(bills_to_confirm(db_session, user.id, date(2027, 5, 12))) == 1


def test_card_bill_in_month_respects_season(db_session):
    from backend.services.forecast_engine import is_card_bill_in_month
    user = _user(db_session)
    account = _checking(db_session, user)
    item = _lawn(db_session, user, account)
    assert is_card_bill_in_month(item, date(2027, 1, 1)) is False
    assert is_card_bill_in_month(item, date(2027, 5, 1)) is True


def test_monthly_equivalent_is_zero_in_an_off_month_not_smoothed():
    from backend.services.recurring_math import monthly_equivalent
    item = SimpleNamespace(amount=D("60.00"), frequency=models.RecurringFrequency.monthly,
                           active_months=SEASON)
    assert monthly_equivalent(item, month=1) == D("0.00")
    assert monthly_equivalent(item, month=6) == D("60.00")
    assert monthly_equivalent(item) == D("60.00")  # no month named: unchanged


def test_reconciliation_does_not_expect_an_off_month_item(db_session):
    from backend.services.reconciliation_helper import _fires_this_month
    user = _user(db_session)
    account = _checking(db_session, user)
    item = _lawn(db_session, user, account)
    assert _fires_this_month(item, 1) is False
    assert _fires_this_month(item, 6) is True


# --- API ---------------------------------------------------------------

@pytest.fixture()
def api(db_session):
    user = _user(db_session, username="seasonal")
    account = _checking(db_session, user)
    db_session.commit()
    app = FastAPI()
    app.include_router(recurring_router_module.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app), account


def _body(account, **kw):
    return {
        "name": "Lawn Care", "amount": "60.00", "type": "expense", "frequency": "monthly",
        "account_id": account.id, "day_of_month": 15, "start_date": "2026-01-01", **kw,
    }


def test_api_create_sorts_and_dedupes(api, db_session):
    client, account = api
    resp = client.post("/recurring", json=_body(account, active_months=[11, 4, 5, 4, 6, 7, 8, 9, 10]))
    assert resp.status_code == 201
    assert resp.json()["active_months"] == [4, 5, 6, 7, 8, 9, 10, 11]
    stored = db_session.query(models.RecurringItem).one()
    assert stored.active_months == SEASON


def test_api_default_is_null(api):
    client, account = api
    assert client.post("/recurring", json=_body(account)).json()["active_months"] is None


@pytest.mark.parametrize("bad", [[], [0], [13], [4, "x"], [-1, 5]])
def test_api_rejects_bad_months(api, bad):
    client, account = api
    assert client.post("/recurring", json=_body(account, active_months=bad)).status_code == 422


def test_api_all_twelve_stores_null(api, db_session):
    client, account = api
    resp = client.post("/recurring", json=_body(account, active_months=list(range(1, 13))))
    assert resp.status_code == 201
    assert resp.json()["active_months"] is None
    assert db_session.query(models.RecurringItem).one().active_months is None


def test_api_patch_sets_and_clears(api):
    client, account = api
    item_id = client.post("/recurring", json=_body(account)).json()["id"]
    resp = client.patch(f"/recurring/{item_id}", json={"active_months": [6, 5]})
    assert resp.json()["active_months"] == [5, 6]
    assert client.patch(f"/recurring/{item_id}", json={"active_months": []}).status_code == 422
    assert client.get(f"/recurring/{item_id}").json()["active_months"] == [5, 6]
    resp = client.patch(f"/recurring/{item_id}", json={"active_months": None})
    assert resp.json()["active_months"] is None
    resp = client.patch(f"/recurring/{item_id}", json={"name": "Lawn"})
    assert resp.json()["active_months"] is None


def test_breakdown_and_contingency_use_the_current_month(db_session, monkeypatch):
    """The Recurring breakdown's per-month figure for a seasonal bill is its
    amount in a season month and 0 in an off month."""
    user = _user(db_session, username="brk")
    account = _checking(db_session, user)
    _lawn(db_session, user, account)
    db_session.commit()
    app = FastAPI()
    app.include_router(recurring_router_module.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: user
    client = TestClient(app)

    class _Today(date):
        fixed = date(2027, 1, 10)

        @classmethod
        def today(cls):
            return cls.fixed

    monkeypatch.setattr(recurring_router_module, "date", _Today)
    jan = client.get("/recurring/breakdown").json()
    assert D(str(jan["expense_monthly"])) == D("0")
    _Today.fixed = date(2027, 6, 10)
    jun = client.get("/recurring/breakdown").json()
    assert D(str(jun["expense_monthly"])) == D("60.00")
