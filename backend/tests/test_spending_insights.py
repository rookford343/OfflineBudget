"""/spending/daily and /spending/insights: context-only views of the same
spend rows every Spending chart reads. Nothing here feeds a budget figure."""
from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import models
from backend.dependencies import get_db, get_current_user
from backend.routers import spending as spending_router_module


@pytest.fixture()
def client(db_session, test_user):
    app = FastAPI()
    app.include_router(spending_router_module.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: test_user
    return TestClient(app)


@pytest.fixture()
def today(monkeypatch):
    """Freeze the router's notion of today to the 15th of a 30-day month."""
    monkeypatch.setattr(spending_router_module, "_today", lambda: date(2026, 11, 15))
    return date(2026, 11, 15)


def _cat(db, user, name, discretionary=True):
    c = models.Category(user_id=user.id, name=name, type=models.CategoryType.expense,
                        is_discretionary=discretionary, color="#abc")
    db.add(c)
    db.commit()
    return c


def _spend(db, user, account, d, amount, desc, category=None):
    db.add(models.Transaction(
        user_id=user.id, account_id=account.id, date=d, amount=Decimal(str(-amount)),
        description=desc, category_id=category.id if category else None))
    db.commit()


def _history(db, user, account, cat, months, per_month, desc="Hist"):
    """One charge on the 3rd of each given (year, month)."""
    for y, m in months:
        _spend(db, user, account, date(y, m, 3), per_month, desc, cat)


SIX = [(2026, 5), (2026, 6), (2026, 7), (2026, 8), (2026, 9), (2026, 10)]


def test_daily_zero_fills_range(client, db_session, test_user, test_account):
    _spend(db_session, test_user, test_account, date(2026, 8, 2), 40, "Lunch")
    rows = client.get("/spending/daily", params={"start": "2026-08-01", "end": "2026-08-03"}).json()
    assert [r["date"] for r in rows] == ["2026-08-01", "2026-08-02", "2026-08-03"]
    assert [Decimal(r["total"]) for r in rows] == [0, 40, 0]
    assert [r["count"] for r in rows] == [0, 1, 0]


def test_daily_rejects_bad_range(client):
    assert client.get("/spending/daily", params={"start": "2026-08-05", "end": "2026-08-01"}).status_code == 400
    assert client.get("/spending/daily", params={"start": "2025-01-01", "end": "2026-08-01"}).status_code == 400


def test_daily_refund_nets(client, db_session, test_user, test_account):
    _spend(db_session, test_user, test_account, date(2026, 8, 2), 40, "Shoes")
    db_session.add(models.Transaction(user_id=test_user.id, account_id=test_account.id,
                                      date=date(2026, 8, 2), amount=Decimal("15"), description="Shoes"))
    db_session.commit()
    [row] = client.get("/spending/daily", params={"start": "2026-08-02", "end": "2026-08-02"}).json()
    assert Decimal(row["total"]) == 25
    assert row["count"] == 1


def _insights(client, **extra):
    return client.get("/spending/insights", params={"year": 2026, "month": 11, **extra}).json()


def test_insights_hot_prorated(client, db_session, test_user, test_account, today):
    dining = _cat(db_session, test_user, "Dining")
    _history(db_session, test_user, test_account, dining, SIX, 600)
    _spend(db_session, test_user, test_account, date(2026, 11, 10), 450, "Big dinner", dining)
    out = _insights(client)
    [hot] = out["hot"]
    assert hot["category_name"] == "Dining"
    assert Decimal(hot["average"]) == 300
    assert Decimal(hot["actual"]) == 450
    assert Decimal(hot["delta"]) == 150
    assert hot["pct"] == pytest.approx(0.5)
    assert out["cooling"] == []


def test_insights_cooling(client, db_session, test_user, test_account, today):
    dining = _cat(db_session, test_user, "Dining")
    _history(db_session, test_user, test_account, dining, SIX, 600)
    _spend(db_session, test_user, test_account, date(2026, 11, 10), 100, "Snack", dining)
    out = _insights(client)
    [cool] = out["cooling"]
    assert Decimal(cool["delta"]) == -200
    assert out["hot"] == []


def test_insights_thresholds(client, db_session, test_user, test_account, today):
    a = _cat(db_session, test_user, "SmallDelta")      # avg 100 -> prorated 50, actual 70: +20 (40%)
    b = _cat(db_session, test_user, "SmallPct")        # avg 2000 -> 1000, actual 1090: +90 (9%)
    _history(db_session, test_user, test_account, a, SIX, 100, "A")
    _history(db_session, test_user, test_account, b, SIX, 2000, "B")
    _spend(db_session, test_user, test_account, date(2026, 11, 2), 70, "A now", a)
    _spend(db_session, test_user, test_account, date(2026, 11, 2), 1090, "B now", b)
    out = _insights(client)
    assert out["hot"] == [] and out["cooling"] == []


def test_insights_skips_short_history(client, db_session, test_user, test_account, today):
    dining = _cat(db_session, test_user, "Dining")
    _history(db_session, test_user, test_account, dining, [(2026, 9), (2026, 10)], 600)
    _spend(db_session, test_user, test_account, date(2026, 11, 10), 900, "Dinner", dining)
    assert _insights(client)["hot"] == []


def test_insights_past_month_not_prorated(client, db_session, test_user, test_account, today):
    dining = _cat(db_session, test_user, "Dining")
    _history(db_session, test_user, test_account, dining, [(2026, 4), (2026, 5), (2026, 6), (2026, 7), (2026, 8), (2026, 9)], 600)
    _spend(db_session, test_user, test_account, date(2026, 10, 10), 800, "Dinner", dining)
    out = client.get("/spending/insights", params={"year": 2026, "month": 10}).json()
    [hot] = out["hot"]
    assert Decimal(hot["average"]) == 600
    assert Decimal(hot["delta"]) == 200


def test_insights_new_merchant(client, db_session, test_user, test_account, today):
    _spend(db_session, test_user, test_account, date(2026, 11, 3), 30, "Brand New Cafe")
    _spend(db_session, test_user, test_account, date(2026, 11, 4), 30, "Old Haunt")
    _spend(db_session, test_user, test_account, date(2025, 12, 5), 30, "Old Haunt")  # 11 months earlier
    db_session.add(models.Transaction(user_id=test_user.id, account_id=test_account.id,
                                      date=date(2026, 11, 5), amount=Decimal("20"), description="Refund Only Co"))
    db_session.commit()
    names = [m["name"] for m in _insights(client)["new_merchants"]]
    assert "Brand New Cafe" in names
    assert "Old Haunt" not in names
    assert "Refund Only Co" not in names


def test_insights_largest_charge(client, db_session, test_user, test_account, today):
    _spend(db_session, test_user, test_account, date(2026, 11, 3), 30, "Small")
    _spend(db_session, test_user, test_account, date(2026, 11, 4), 300, "Large")
    largest = _insights(client)["largest"]
    assert largest["description"] == "Large"
    assert Decimal(largest["amount"]) == 300
    assert largest["source"] == "checking"


def test_insights_empty_month_has_no_largest(client, today):
    out = _insights(client)
    assert out == {"hot": [], "cooling": [], "new_merchants": [], "largest": None}


def test_insights_variable_only_respected(client, db_session, test_user, test_account, today):
    fixed = _cat(db_session, test_user, "Housing", discretionary=False)
    _history(db_session, test_user, test_account, fixed, SIX, 600)
    _spend(db_session, test_user, test_account, date(2026, 11, 3), 1500, "Landlord", fixed)
    on = _insights(client)
    assert on["largest"]["description"] == "Landlord"
    assert [h["category_name"] for h in on["hot"]] == ["Housing"]
    off = _insights(client, variable_only="true")
    assert off["largest"] is None and off["hot"] == [] and off["new_merchants"] == []


# --- one percentage basis (polish round) ------------------------------------

def test_pace_average_rules():
    from backend.services.spending_insights import pace_average
    today = date(2026, 11, 15)
    six = {(2026, m): Decimal(600) for m in range(5, 11)}
    assert pace_average(six, 2026, 11, today) == 300          # prorated 15/30
    assert pace_average({k: v for k, v in six.items() if k[1] < 10}, 2026, 10, today) == 600  # past month, whole
    short = {(2026, 9): Decimal(600), (2026, 10): Decimal(600)}
    assert pace_average(short, 2026, 11, today) is None       # span 2 < 3
    assert pace_average({}, 2026, 11, today) is None
    # gap months count toward the span (first spend 6 months back, one month only)
    assert pace_average({(2026, 5): Decimal(600)}, 2026, 11, today) == Decimal(600) / 6 * Decimal("0.5")


def test_history_pace_average_matches_insights_basis(client, db_session, test_user, test_account, today):
    dining = _cat(db_session, test_user, "Dining")
    _history(db_session, test_user, test_account, dining, SIX, 600)
    _spend(db_session, test_user, test_account, date(2026, 11, 10), 450, "Big dinner", dining)
    [hot] = _insights(client)["hot"]
    h = client.get("/spending/category-history", params={"category_id": dining.id}).json()
    pace = Decimal(h["pace_average"])
    current = Decimal(h["months"][-1]["total"])
    assert float((current - pace) / pace) == pytest.approx(hot["pct"], abs=0.005)
    assert pace == Decimal(hot["average"])
    # the chart average is a different (unprorated, 11-month) figure and stays
    assert Decimal(h["average"]) != pace


def test_history_pace_average_null_when_short_and_for_merchant(client, db_session, test_user, test_account, today):
    dining = _cat(db_session, test_user, "Dining")
    _history(db_session, test_user, test_account, dining, [(2026, 9), (2026, 10)], 100, desc="Cafe")
    h = client.get("/spending/category-history", params={"category_id": dining.id}).json()
    assert h["pace_average"] is None
    _history(db_session, test_user, test_account, dining, SIX[:2], 100, desc="Cafe")  # first spend May
    m = client.get("/spending/merchant-history", params={"name": "Cafe"}).json()
    assert Decimal(m["pace_average"]) == Decimal(100 * 4) / 6 * Decimal("0.5")
