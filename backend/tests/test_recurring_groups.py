"""Recurring-tab category groups: the flag and per-list group totals."""
from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import models
from backend.dependencies import get_db, get_current_user
from backend.routers import categories as categories_router_module
from backend.routers import recurring as recurring_router_module


@pytest.fixture()
def client(db_session):
    user = models.User(username="groups", hashed_password="x", display_name="Groups")
    db_session.add(user)
    db_session.flush()
    account = models.Account(
        user_id=user.id, name="Checking", type=models.AccountType.checking,
        current_balance=Decimal("1000.00"),
    )
    card = models.CreditCard(
        user_id=user.id, name="Visa", credit_limit=Decimal("5000"), statement_day=1, due_day=20,
        current_balance=Decimal("0"),
    )
    db_session.add_all([account, card])
    db_session.commit()

    app = FastAPI()
    app.include_router(recurring_router_module.router)
    app.include_router(categories_router_module.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app), user, account, card


def _cat(db, user, **kw):
    defaults = dict(user_id=user.id, name="Category", type=models.CategoryType.expense)
    defaults.update(kw)
    cat = models.Category(**defaults)
    db.add(cat)
    db.flush()
    return cat


def _sub(db, user, **kw):
    """A subcategory under a fresh top-level parent."""
    parent = _cat(db, user, name=f"Top {kw.get('name', '')}")
    return _cat(db, user, parent_id=parent.id, **kw)


def _item(db, user, account, **kw):
    defaults = dict(
        user_id=user.id, account_id=account.id, name="Thing",
        amount=Decimal("100.00"), type=models.RecurringType.expense,
        frequency=models.RecurringFrequency.monthly, day_of_month=1,
        start_date=date(2026, 1, 1),
    )
    defaults.update(kw)
    item = models.RecurringItem(**defaults)
    db.add(item)
    db.flush()
    return item


def _groups(test_client):
    resp = test_client.get("/recurring/breakdown")
    assert resp.status_code == 200
    return resp.json()["list_groups"]


def test_patch_sets_recurring_group(client, db_session):
    tc, user, *_ = client
    cat = _sub(db_session, user, name="Home")
    db_session.commit()
    resp = tc.patch(f"/categories/{cat.id}", json={"recurring_group": True})
    assert resp.status_code == 200
    assert resp.json()["recurring_group"] is True
    resp = tc.patch(f"/categories/{cat.id}", json={"recurring_group": False})
    assert resp.json()["recurring_group"] is False


def test_patch_recurring_group_on_child_allowed(client, db_session):
    tc, user, *_ = client
    parent = _cat(db_session, user, name="Wants")
    child = _cat(db_session, user, name="Subscriptions", parent_id=parent.id)
    db_session.commit()
    resp = tc.patch(f"/categories/{child.id}", json={"recurring_group": True})
    assert resp.status_code == 200
    assert resp.json()["recurring_group"] is True
    resp = tc.patch(f"/categories/{child.id}", json={"recurring_group": False})
    assert resp.json()["recurring_group"] is False


def test_patch_recurring_group_on_top_level_rejected(client, db_session):
    tc, user, *_ = client
    top = _cat(db_session, user, name="Wants")
    db_session.commit()
    resp = tc.patch(f"/categories/{top.id}", json={"recurring_group": True})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Only a subcategory can be a recurring group"
    db_session.refresh(top)
    assert not top.recurring_group


def test_patch_recurring_group_false_on_top_level_allowed(client, db_session):
    tc, user, *_ = client
    top = _cat(db_session, user, name="Wants", recurring_group=True)
    db_session.commit()
    resp = tc.patch(f"/categories/{top.id}", json={"recurring_group": False})
    assert resp.status_code == 200
    assert resp.json()["recurring_group"] is False


def test_patch_recurring_group_on_income_category_rejected(client, db_session):
    tc, user, *_ = client
    inc_parent = _cat(db_session, user, name="Earnings", type=models.CategoryType.income)
    inc = _cat(db_session, user, name="Pay", type=models.CategoryType.income, parent_id=inc_parent.id)
    db_session.commit()
    resp = tc.patch(f"/categories/{inc.id}", json={"recurring_group": True})
    assert resp.status_code == 400
    assert "Only an expense category" in resp.json()["detail"]
    db_session.refresh(inc)
    assert not inc.recurring_group


def test_flagged_child_groups_its_items_under_child_name(client, db_session):
    tc, user, account, _ = client
    parent = _cat(db_session, user, name="Wants")
    child = _cat(db_session, user, name="Subscriptions", parent_id=parent.id, recurring_group=True)
    a = _item(db_session, user, account, amount=Decimal("15.00"), category_id=child.id)
    b = _item(db_session, user, account, amount=Decimal("10.00"), category_id=child.id)
    db_session.commit()
    groups = _groups(tc)
    assert len(groups) == 1
    g = groups[0]
    assert g["category_id"] == child.id and g["name"] == "Subscriptions"
    assert Decimal(g["monthly"]) == Decimal("25.00")
    assert sorted(g["item_ids"]) == sorted([a.id, b.id])


def test_flagged_top_level_category_ignored(client, db_session):
    tc, user, account, _ = client
    parent = _cat(db_session, user, name="Wants", recurring_group=True)
    child = _cat(db_session, user, name="Subscriptions", parent_id=parent.id)
    _item(db_session, user, account, amount=Decimal("50.00"), category_id=parent.id)
    kept = _item(db_session, user, account, amount=Decimal("70.00"), category_id=child.id)
    db_session.commit()
    assert _groups(tc) == []
    child.recurring_group = True
    db_session.commit()
    groups = _groups(tc)
    assert len(groups) == 1 and groups[0]["item_ids"] == [kept.id]


def test_card_item_on_flagged_child_grouped(client, db_session):
    tc, user, account, card = client
    parent = _cat(db_session, user, name="Wants")
    child = _cat(db_session, user, name="Subscriptions", parent_id=parent.id, recurring_group=True)
    crd = _item(db_session, user, account, amount=Decimal("12.00"), category_id=child.id, card_id=card.id)
    db_session.commit()
    groups = _groups(tc)
    assert len(groups) == 1
    assert groups[0]["list"] == "card" and groups[0]["item_ids"] == [crd.id]
    assert groups[0]["name"] == "Subscriptions"


def test_list_groups_split_by_checking_and_card(client, db_session):
    tc, user, account, card = client
    cat = _sub(db_session, user, name="Home", recurring_group=True)
    chk = _item(db_session, user, account, amount=Decimal("40.00"), category_id=cat.id)
    crd = _item(db_session, user, account, amount=Decimal("90.00"), category_id=cat.id, card_id=card.id)
    db_session.commit()
    groups = _groups(tc)
    assert [g["list"] for g in groups] == ["checking", "card"]
    assert groups[0]["item_ids"] == [chk.id] and Decimal(groups[0]["monthly"]) == Decimal("40.00")
    assert groups[1]["item_ids"] == [crd.id] and Decimal(groups[1]["monthly"]) == Decimal("90.00")


def test_list_groups_ordered_by_monthly_desc_within_list(client, db_session):
    tc, user, account, _ = client
    small = _sub(db_session, user, name="Small", recurring_group=True)
    big = _sub(db_session, user, name="Big", recurring_group=True)
    _item(db_session, user, account, amount=Decimal("10.00"), category_id=small.id)
    _item(db_session, user, account, amount=Decimal("200.00"), category_id=big.id)
    db_session.commit()
    assert [g["name"] for g in _groups(tc)] == ["Big", "Small"]


def test_list_groups_monthly_matches_by_category(client, db_session):
    tc, user, account, _ = client
    cat = _sub(db_session, user, name="Insurance", recurring_group=True)
    _item(
        db_session, user, account, amount=Decimal("1200.00"), category_id=cat.id,
        frequency=models.RecurringFrequency.yearly,
        month_of_year=3,
    )
    sibling = _cat(db_session, user, name="Auto", parent_id=cat.parent_id)
    _item(db_session, user, account, amount=Decimal("600.00"), category_id=sibling.id)
    db_session.commit()
    data = tc.get("/recurring/breakdown").json()
    g = next(x for x in data["list_groups"] if x["category_id"] == cat.id)
    assert Decimal(g["monthly"]) == Decimal("100.00")
    by_cat = next(x for x in data["by_category"] if x["group_id"] == cat.parent_id)
    assert Decimal(by_cat["monthly"]) == Decimal("100.00") + Decimal("600.00")


def test_unflagged_and_uncategorized_not_grouped(client, db_session):
    tc, user, account, _ = client
    plain = _cat(db_session, user, name="Plain")
    other = models.User(username="other", hashed_password="x", display_name="O")
    db_session.add(other)
    db_session.flush()
    foreign_parent = _cat(db_session, other, name="ForeignTop")
    foreign = _cat(db_session, other, name="Foreign", parent_id=foreign_parent.id, recurring_group=True)
    _item(db_session, user, account, category_id=plain.id)
    _item(db_session, user, account, category_id=None)
    _item(db_session, user, account, category_id=foreign.id)
    db_session.commit()
    assert _groups(tc) == []


def test_inactive_income_and_card_payments_excluded(client, db_session):
    tc, user, account, _ = client
    cat = _sub(db_session, user, name="Home", recurring_group=True)
    keep = _item(db_session, user, account, amount=Decimal("30.00"), category_id=cat.id)
    _item(db_session, user, account, category_id=cat.id, is_active=False)
    _item(db_session, user, account, category_id=cat.id, type=models.RecurringType.income)
    _item(db_session, user, account, category_id=cat.id, type=models.RecurringType.credit_card_payment)
    db_session.commit()
    groups = _groups(tc)
    assert len(groups) == 1
    assert groups[0]["item_ids"] == [keep.id]
    assert Decimal(groups[0]["monthly"]) == Decimal("30.00")


def test_list_groups_owner_scoped(client, db_session):
    tc, user, account, _ = client
    other = models.User(username="other2", hashed_password="x", display_name="O2")
    db_session.add(other)
    db_session.flush()
    other_acct = models.Account(
        user_id=other.id, name="C", type=models.AccountType.checking,
        current_balance=Decimal("0"),
    )
    db_session.add(other_acct)
    db_session.flush()
    ocat = _cat(db_session, other, name="Theirs", recurring_group=True)
    _item(db_session, other, other_acct, category_id=ocat.id)
    db_session.commit()
    assert _groups(tc) == []
