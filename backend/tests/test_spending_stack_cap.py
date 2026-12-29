"""The stacked 'Spending by Category' chart names every category in normal use
and drills into the synthetic tail bucket through the real category ids."""
from datetime import date
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import models
from backend.dependencies import get_current_user, get_db
from backend.routers import budget as budget_router_module
from backend.routers import spending as spending_router_module
from backend.routers.spending import _MAX_STACK_CATEGORIES, _OTHER_CATEGORY_ID


def _setup(db, n):
    user = models.User(username="stack", hashed_password="x", display_name="Stack")
    db.add(user)
    db.flush()
    acct = models.Account(user_id=user.id, name="Checking", type=models.AccountType.checking,
                          current_balance=Decimal("1000.00"))
    db.add(acct)
    db.flush()
    ids = []
    for i in range(n):
        cat = models.Category(user_id=user.id, name=f"Cat {i}", type=models.CategoryType.expense,
                              color="#888888", sort_order=i)
        db.add(cat)
        db.flush()
        ids.append(cat.id)
        db.add(models.Transaction(
            user_id=user.id, account_id=acct.id, date=date(2026, 8, 10),
            amount=-(Decimal("10.00") * (n - i)), description=f"Shop {i}",
            is_actual=True, category_id=cat.id,
        ))
    db.commit()
    return user, ids


def _client(db, user):
    app = FastAPI()
    app.include_router(spending_router_module.router)
    app.include_router(budget_router_module.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def _monthly(c):
    r = c.get("/spending/monthly-by-category", params={"start": "2026-08-01", "end": "2026-08-31"})
    assert r.status_code == 200
    return r.json()[0]


def test_cap_is_twelve():
    assert _MAX_STACK_CATEGORIES == 12


def test_ten_categories_all_named_no_tail(db_session):
    user, ids = _setup(db_session, 10)
    row = _monthly(_client(db_session, user))
    assert {c["category_id"] for c in row["categories"]} == set(ids)
    assert row["collapsed_category_ids"] == []


def test_fourteen_categories_collapse_tail_into_everything_else(db_session):
    user, ids = _setup(db_session, 14)
    row = _monthly(_client(db_session, user))
    names = [c["category_name"] for c in row["categories"]]
    assert len(names) == 13
    assert names[-1] == "Everything else"
    assert "Other" not in names
    tail = row["categories"][-1]
    assert tail["category_id"] == _OTHER_CATEGORY_ID
    assert sorted(row["collapsed_category_ids"]) == sorted(ids[12:])
    assert Decimal(tail["total"]) == Decimal("20.00") + Decimal("10.00")


def test_breakdown_by_category_ids_merges_merchants(db_session):
    user, ids = _setup(db_session, 14)
    c = _client(db_session, user)
    r = c.get("/budget/category-breakdown",
              params=[("category_ids", ids[12]), ("category_ids", ids[13]), ("year", 2026), ("month", 8)])
    assert r.status_code == 200
    assert {m["name"].lower() for m in r.json()} == {"shop 12", "shop 13"}


def test_breakdown_needs_exactly_one_selector(db_session):
    user, ids = _setup(db_session, 2)
    c = _client(db_session, user)
    assert c.get("/budget/category-breakdown", params={"year": 2026, "month": 8}).status_code == 400
    r = c.get("/budget/category-breakdown",
              params={"category_id": ids[0], "category_ids": [ids[1]], "year": 2026, "month": 8})
    assert r.status_code == 400


def _budget(db, user, cat_ids):
    for cid in cat_ids:
        db.add(models.BudgetAllocation(user_id=user.id, category_id=cid, year=2025, month=0,
                                       budgeted_amount=Decimal("5.00")))
    db.commit()


def test_budgeted_small_category_survives_collapse(db_session):
    user, ids = _setup(db_session, 14)
    _budget(db_session, user, [ids[13]])  # smallest of 14
    row = _monthly(_client(db_session, user))
    named = [c["category_id"] for c in row["categories"] if c["category_id"] != _OTHER_CATEGORY_ID]
    assert ids[13] in named
    assert len(named) == 12  # budgeted one takes a slot; largest 11 unbudgeted fill the rest
    assert ids[11] not in named
    assert sorted(row["collapsed_category_ids"]) == sorted([ids[11], ids[12]])
    # ordering still by span total
    assert named == ids[:11] + [ids[13]]


def test_unbudgeted_small_still_collapses(db_session):
    user, ids = _setup(db_session, 14)
    _budget(db_session, user, [ids[0]])
    row = _monthly(_client(db_session, user))
    assert row["categories"][-1]["category_id"] == _OTHER_CATEGORY_ID
    assert sorted(row["collapsed_category_ids"]) == sorted(ids[12:])


def test_more_than_twelve_budgeted_all_named_no_tail(db_session):
    user, ids = _setup(db_session, 15)
    _budget(db_session, user, ids[:14])
    row = _monthly(_client(db_session, user))
    named = [c["category_id"] for c in row["categories"]]
    assert set(ids[:14]) <= set(named)
    # the one unbudgeted category is beyond the cap and collapses alone
    assert row["collapsed_category_ids"] == [ids[14]]


def test_more_than_twelve_budgeted_all_named_when_all_budgeted(db_session):
    user, ids = _setup(db_session, 14)
    _budget(db_session, user, ids)
    row = _monthly(_client(db_session, user))
    assert [c["category_id"] for c in row["categories"]] == ids
    assert row["collapsed_category_ids"] == []


def test_sankey_keeps_budgeted_small_category(db_session):
    user, ids = _setup(db_session, 14)
    _budget(db_session, user, [ids[13]])
    r = _client(db_session, user).get("/spending/sankey/2026/8")
    assert r.status_code == 200
    names = {n["name"] for n in r.json()["nodes"]}
    assert "Cat 13" in names
    assert "Cat 11" not in names and "Cat 12" not in names
    assert "Everything else" in names
