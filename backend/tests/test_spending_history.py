"""/spending/category-history and /spending/merchant-history: context-only
twelve-month views built from the same spend rows every Spending chart reads."""
from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import models
from backend.dependencies import get_db, get_current_user
from backend.routers import spending as spending_router_module


@pytest.fixture()
def client(db_session, test_user, monkeypatch):
    monkeypatch.setattr(spending_router_module, "_today", lambda: date(2026, 11, 15))
    app = FastAPI()
    app.include_router(spending_router_module.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: test_user
    return TestClient(app)


def _cat(db, user, name, parent=None):
    c = models.Category(user_id=user.id, name=name, type=models.CategoryType.expense,
                        is_discretionary=True, parent_id=parent.id if parent else None)
    db.add(c)
    db.commit()
    return c


def _spend(db, user, account, d, amount, desc, category=None):
    db.add(models.Transaction(
        user_id=user.id, account_id=account.id, date=d, amount=Decimal(str(-amount)),
        description=desc, category_id=category.id if category else None))
    db.commit()


def test_category_history_shape_and_average(client, db_session, test_user, test_account):
    cat = _cat(db_session, test_user, "Dining")
    _spend(db_session, test_user, test_account, date(2026, 11, 2), 90, "Cafe", cat)   # current month
    _spend(db_session, test_user, test_account, date(2026, 10, 2), 40, "Cafe", cat)
    _spend(db_session, test_user, test_account, date(2026, 9, 2), 20, "Diner", cat)
    r = client.get("/spending/category-history", params={"category_id": cat.id})
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "Dining"
    months = body["months"]
    assert [m["month"] for m in months][0] == "2025-12"
    assert [m["month"] for m in months][-1] == "2026-11"
    assert len(months) == 12
    totals = {m["month"]: Decimal(m["total"]) for m in months}
    assert totals["2026-11"] == 90 and totals["2026-10"] == 40 and totals["2026-08"] == 0
    # Average covers the 11 full months only (current month excluded).
    assert Decimal(body["average"]) == Decimal("60") / 11
    assert [t["name"] for t in body["top"]] == ["Cafe", "Diner"]
    assert body["recent"] is None


def test_category_history_parent_includes_children(client, db_session, test_user, test_account):
    parent = _cat(db_session, test_user, "Food")
    child = _cat(db_session, test_user, "Groceries", parent)
    _spend(db_session, test_user, test_account, date(2026, 11, 3), 30, "Market", child)
    _spend(db_session, test_user, test_account, date(2026, 11, 4), 10, "Bakery", parent)
    body = client.get("/spending/category-history", params={"category_id": parent.id}).json()
    assert Decimal(body["months"][-1]["total"]) == 40
    assert {t["name"] for t in body["top"]} == {"Market", "Bakery"}
    child_body = client.get("/spending/category-history", params={"category_id": child.id}).json()
    assert Decimal(child_body["months"][-1]["total"]) == 30


def test_merchant_history_matches_alias_display_name(client, db_session, test_user, test_account):
    db_session.add(models.MerchantAlias(user_id=test_user.id, pattern="AMZN", display_name="Amazon"))
    db_session.commit()
    _spend(db_session, test_user, test_account, date(2026, 11, 3), 12, "AMZN Mktp 123")
    _spend(db_session, test_user, test_account, date(2026, 10, 3), 8, "AMZN Mktp 456")
    _spend(db_session, test_user, test_account, date(2026, 10, 4), 5, "Other Shop")
    body = client.get("/spending/merchant-history", params={"name": "Amazon"}).json()
    totals = {m["month"]: Decimal(m["total"]) for m in body["months"]}
    assert totals["2026-11"] == 12 and totals["2026-10"] == 8
    assert body["top"] is None
    assert [Decimal(i["amount"]) for i in body["recent"]] == [12, 8]
    assert body["recent"][0]["date"] == "2026-11-03"


def test_history_refund_only_month_no_500(client, db_session, test_user, test_account):
    cat = _cat(db_session, test_user, "Shopping")
    _spend(db_session, test_user, test_account, date(2026, 9, 20), 10, "Store", cat)
    db_session.add(models.Transaction(
        user_id=test_user.id, account_id=test_account.id, date=date(2026, 10, 5),
        amount=Decimal("25"), description="Store", category_id=cat.id))
    db_session.commit()
    for path, params in (("category-history", {"category_id": cat.id}), ("merchant-history", {"name": "Store"})):
        r = client.get(f"/spending/{path}", params=params)
        assert r.status_code == 200, r.text
        totals = {m["month"]: Decimal(m["total"]) for m in r.json()["months"]}
        assert totals["2026-09"] == 10 and totals["2026-10"] == -25


def test_history_months_clamped(client, db_session, test_user, test_account):
    cat = _cat(db_session, test_user, "Misc")
    assert len(client.get("/spending/category-history", params={"category_id": cat.id, "months": 99}).json()["months"]) == 24
    low = client.get("/spending/category-history", params={"category_id": cat.id, "months": 0}).json()
    assert len(low["months"]) == 1 and low["average"] is None
