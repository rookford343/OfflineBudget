"""`variable_only` hides constant expenses (fixed-category rows and rows tied
to a non-varying Recurring item) from the Spending endpoints. Context only:
with the flag off every endpoint must return exactly what it did before."""
from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import models
from backend.dependencies import get_db, get_current_user
from backend.routers import spending as spending_router_module

PARAMS = {"start": "2026-08-01", "end": "2026-08-31"}
ENDPOINTS = ["/spending/monthly", "/spending/transactions", "/spending/monthly-by-category",
             "/spending/by-category", "/spending/by-merchant"]


@pytest.fixture()
def client(db_session, test_user):
    app = FastAPI()
    app.include_router(spending_router_module.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: test_user
    return TestClient(app)


def _cat(db, user, name, discretionary):
    c = models.Category(user_id=user.id, name=name, type=models.CategoryType.expense,
                        is_discretionary=discretionary)
    db.add(c)
    db.commit()
    return c


def _item(db, user, account, name, varies, category=None):
    item = models.RecurringItem(
        user_id=user.id, account_id=account.id, name=name, amount=Decimal("50.00"),
        type=models.RecurringType.expense, day_of_month=5, start_date=date(2026, 1, 1),
        amount_varies=varies, category_id=category.id if category else None,
    )
    db.add(item)
    db.commit()
    return item


@pytest.fixture()
def seeded(db_session, test_user, test_account, test_card):
    u, db = test_user, db_session
    fixed = _cat(db, u, "Housing", False)
    wants = _cat(db, u, "Dining", True)
    subs = _item(db, u, test_account, "Streaming", False, wants)
    power = _item(db, u, test_account, "Power", True, fixed)
    db.add_all([
        models.Transaction(user_id=u.id, account_id=test_account.id, date=date(2026, 8, 1),
                           amount=Decimal("-1000.00"), description="Mortgage", category_id=fixed.id),
        models.CreditCardTransaction(user_id=u.id, card_id=test_card.id, date=date(2026, 8, 2),
                                     amount=Decimal("15.00"), merchant="Streamflix",
                                     category_id=wants.id, recurring_item_id=subs.id),
        models.Transaction(user_id=u.id, account_id=test_account.id, date=date(2026, 8, 3),
                           amount=Decimal("-80.00"), description="City Power", category_id=fixed.id,
                           recurring_item_id=power.id),
        models.Transaction(user_id=u.id, account_id=test_account.id, date=date(2026, 8, 4),
                           amount=Decimal("-12.00"), description="Mystery Shop"),
        models.CreditCardTransaction(user_id=u.id, card_id=test_card.id, date=date(2026, 8, 5),
                                     amount=Decimal("30.00"), merchant="Taco Place", category_id=wants.id),
    ])
    db.commit()


def _names(client, **extra):
    rows = client.get("/spending/transactions", params={**PARAMS, **extra}).json()
    return {r["description"] for r in rows}


def test_fixed_category_row_hidden(client, seeded):
    assert "Mortgage" in _names(client)
    assert "Mortgage" not in _names(client, variable_only="true")
    [m] = client.get("/spending/monthly", params={**PARAMS, "variable_only": "true"}).json()
    assert Decimal(m["total"]) == Decimal("30.00") + Decimal("12.00") + Decimal("80.00")


def test_recurring_linked_row_in_discretionary_category_hidden(client, seeded):
    assert "Streamflix" in _names(client)
    assert "Streamflix" not in _names(client, variable_only="true")


def test_amount_varies_bill_stays_visible(client, seeded):
    assert "City Power" in _names(client, variable_only="true")


def test_uncategorized_unlinked_visible(client, seeded):
    names = _names(client, variable_only="true")
    assert {"Mystery Shop", "Taco Place"} <= names


@pytest.mark.parametrize("path", ENDPOINTS)
def test_flag_off_parity(client, seeded, path):
    assert client.get(path, params=PARAMS).json() == \
        client.get(path, params={**PARAMS, "variable_only": "false"}).json()


def test_by_merchant_variable_only(client, seeded):
    base = {e["name"]: Decimal(e["total"]) for e in client.get("/spending/by-merchant", params=PARAMS).json()}
    var = {e["name"]: Decimal(e["total"]) for e in
           client.get("/spending/by-merchant", params={**PARAMS, "variable_only": "true"}).json()}
    assert "Mortgage" in base and "Streamflix" in base
    assert "Mortgage" not in var and "Streamflix" not in var
    assert "City Power" in var and "Taco Place" in var


def test_by_category_variable_only(client, seeded):
    def total(**extra):
        return Decimal(client.get("/spending/by-category", params={**PARAMS, **extra}).json()["total_actual"])
    assert total() == Decimal("1125.00")
    assert total(variable_only="true") == Decimal("110.00")


def test_monthly_by_category_variable_only(client, seeded):
    rows = client.get("/spending/monthly-by-category", params={**PARAMS, "variable_only": "true"}).json()
    total = sum(Decimal(c["total"]) for row in rows for c in row["categories"])
    assert total == Decimal("110.00")  # uncategorized Mystery Shop has no category band
