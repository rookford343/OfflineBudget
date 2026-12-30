"""/spending/daily-patterns: context-only big-spend-day analysis built on
daily_totals. Nothing here feeds a budget figure."""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import models
from backend.dependencies import get_db, get_current_user
from backend.routers import spending as spending_router_module

TODAY = date(2026, 11, 15)  # a Sunday


@pytest.fixture()
def client(db_session, test_user):
    app = FastAPI()
    app.include_router(spending_router_module.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: test_user
    return TestClient(app)


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(spending_router_module, "_today", lambda: TODAY)
    return TODAY


def _cat(db, user, name, discretionary=True):
    c = models.Category(user_id=user.id, name=name, type=models.CategoryType.expense,
                        is_discretionary=discretionary, color="#abc")
    db.add(c)
    db.commit()
    return c


def _spend(db, user, account, d, amount, desc="Spend", category=None):
    db.add(models.Transaction(
        user_id=user.id, account_id=account.id, date=d, amount=Decimal(str(-amount)),
        description=desc, category_id=category.id if category else None))
    db.commit()


def _base(db, user, account, amounts, start=date(2026, 10, 1)):
    """One charge per consecutive day starting at `start`."""
    for i, a in enumerate(amounts):
        _spend(db, user, account, start + timedelta(days=i), a, f"Base{i}")


def _get(client, **params):
    r = client.get("/spending/daily-patterns", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_patterns_threshold_top_10pct(client, db_session, test_user, test_account):
    _base(db_session, test_user, test_account, range(1, 21))  # 1..20 -> nearest rank 18
    out = _get(client)
    assert out["enough_history"] is True
    assert Decimal(out["threshold"]) == 18
    assert out["big_day_count"] == 3
    assert out["window_start"] == "2025-11-15"
    assert out["window_end"] == "2026-11-15"


def test_patterns_ties_at_threshold_all_count(client, db_session, test_user, test_account):
    _base(db_session, test_user, test_account, [1] * 15 + [50] * 5)
    out = _get(client)
    assert Decimal(out["threshold"]) == 50
    assert out["big_day_count"] == 5


def _saturday_fixture(db, user, account):
    _base(db, user, account, [1] * 20)  # Oct 1-20
    for d in (date(2026, 10, 24), date(2026, 10, 31), date(2026, 11, 7)):  # Saturdays
        _spend(db, user, account, d, 100, "Big")
    _spend(db, user, account, date(2026, 10, 30), 100, "Big")  # Friday


def test_patterns_weekday_counts_and_share(client, db_session, test_user, test_account):
    _saturday_fixture(db_session, test_user, test_account)
    out = _get(client)
    assert out["big_day_count"] == 4
    days = out["weekdays"]
    assert [w["weekday"] for w in days] == list(range(7))
    assert days[0]["name"] == "Sunday" and days[6]["name"] == "Saturday"
    assert max(days, key=lambda w: w["big_days"])["weekday"] == 6
    assert days[6]["big_days"] == 3 and days[6]["share"] == pytest.approx(0.75)
    assert days[5]["big_days"] == 1 and days[5]["share"] == pytest.approx(0.25)
    saturdays = sum(1 for i in range(366)
                    if (date(2025, 11, 15) + timedelta(days=i)).weekday() == 5)
    # Oct 3, 10, 17 are Saturdays carrying 1 each, plus three 100s.
    assert float(days[6]["avg_spend"]) == pytest.approx(303 / saturdays, abs=0.01)


def test_patterns_month_parts_and_top_dates(client, db_session, test_user, test_account):
    _base(db_session, test_user, test_account, [1] * 20)
    for d, amt in [(date(2025, 11, 24), 100), (date(2026, 10, 24), 100), (date(2026, 11, 7), 200),
                   (date(2026, 10, 30), 100), (date(2026, 10, 31), 100)]:
        _spend(db_session, test_user, test_account, d, amt, "Big")
    out = _get(client)
    assert out["big_day_count"] == 5
    parts = {p["label"]: p for p in out["month_parts"]}
    assert list(parts) == ["1–7", "8–14", "15–21", "22–end"]
    assert [p["big_days"] for p in parts.values()] == [1, 0, 0, 4]
    assert parts["22–end"]["share"] == pytest.approx(0.8)
    assert out["top_dates_of_month"] == [24, 7, 30]  # count, then total, then earlier date


def test_patterns_top_days_sorted_max5(client, db_session, test_user, test_account):
    _base(db_session, test_user, test_account, [1] * 20)
    for i, amt in enumerate([300, 700, 500, 900, 200, 800, 600]):
        _spend(db_session, test_user, test_account, date(2026, 9, 1) + timedelta(days=i), amt, "Big")
    top = _get(client)["top_days"]
    assert [Decimal(t["total"]) for t in top] == [900, 800, 700, 600, 500]
    assert top[0]["date"] == "2026-09-04" and top[0]["count"] == 1


def test_patterns_not_enough_history(client, db_session, test_user, test_account):
    _base(db_session, test_user, test_account, range(1, 20))  # 19 days
    out = _get(client)
    assert out["enough_history"] is False
    assert out["threshold"] is None
    assert out["big_day_count"] == 0
    assert out["weekdays"] == out["month_parts"] == out["top_dates_of_month"] == out["top_days"] == []


def test_patterns_all_zero_history(client):
    out = _get(client)
    assert out["enough_history"] is False
    assert out["threshold"] is None


def test_patterns_refund_days_never_big(client, db_session, test_user, test_account):
    _base(db_session, test_user, test_account, range(1, 21))
    db_session.add(models.Transaction(user_id=test_user.id, account_id=test_account.id,
                                      date=date(2026, 10, 25), amount=Decimal("500"),
                                      description="Refund only"))
    db_session.commit()
    out = _get(client)
    assert out["enough_history"] is True
    assert Decimal(out["threshold"]) == 18
    assert out["big_day_count"] == 3
    assert all(date.fromisoformat(t["date"]) != date(2026, 10, 25) for t in out["top_days"])
    assert all(Decimal(t["total"]) > 0 for t in out["top_days"])


def test_patterns_variable_only_respected(client, db_session, test_user, test_account):
    fixed = _cat(db_session, test_user, "Housing", discretionary=False)
    for i in range(20):
        _spend(db_session, test_user, test_account, date(2026, 10, 1) + timedelta(days=i), 5, "Fixed", fixed)
    assert _get(client)["enough_history"] is True
    off = _get(client, variable_only="true")
    assert off["enough_history"] is False
    assert off["top_days"] == []


def test_patterns_quiet_fields(client, db_session, test_user, test_account):
    # 20 spend days (Oct 1-20, 10 each) in a 366-day window: the rest are no-spend.
    _base(db_session, test_user, test_account, [10] * 20)
    out = _get(client)
    assert out["no_spend_days"] == 366 - 20
    parts = {p["label"]: Decimal(p["avg_spend"]) for p in out["month_parts"]}
    assert set(parts) == {"1–7", "8–14", "15–21", "22–end"}
    assert all(v >= 0 for v in parts.values())
    # 1-7 holds spend in Oct only; 22-end has none, so it is the lightest.
    assert parts["22–end"] == 0
    assert parts["1–7"] > parts["22–end"]
    assert len(out["quiet_weekdays"]) == 2
    avg = {w["weekday"]: Decimal(w["avg_spend"]) for w in out["weekdays"]}
    quiet = out["quiet_weekdays"]
    assert avg[quiet[0]] <= avg[quiet[1]] <= min(v for k, v in avg.items() if k not in quiet)


def test_patterns_quiet_counts_purchase_days(client, db_session, test_user, test_account):
    """A charge posted on the 2nd but bought on the 31st is not a no-spend 31st."""
    _base(db_session, test_user, test_account, [10] * 19)  # Oct 1-19
    db_session.add(models.Transaction(
        user_id=test_user.id, account_id=test_account.id, date=date(2026, 11, 2),
        purchase_date=date(2026, 10, 31), amount=Decimal("-40"), description="Late post"))
    db_session.commit()
    out = _get(client)
    assert out["enough_history"] is True
    assert out["no_spend_days"] == 366 - 20


def test_patterns_not_enough_history_quiet_defaults(client):
    out = _get(client)
    assert out["no_spend_days"] == 0
    assert out["quiet_weekdays"] == []
