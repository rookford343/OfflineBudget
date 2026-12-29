"""Amazon spending summary and item list endpoints. Invented data."""
from datetime import date, datetime
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import models
from backend.dependencies import get_current_user
from backend.routers import amazon as amazon_router

RANGE = {"start": "2026-09-01", "end": "2026-11-30"}


@pytest.fixture()
def member(db_session, test_user):
    m = models.HouseholdMember(user_id=test_user.id, name="Pat")
    db_session.add(m)
    db_session.commit()
    return m


@pytest.fixture()
def imp(db_session, test_user, member):
    i = models.AmazonImport(user_id=test_user.id, member_id=member.id, file_kind="csv",
                            imported_at=datetime(2026, 11, 20, 9, 0))
    db_session.add(i)
    db_session.commit()
    return i


@pytest.fixture()
def client(db_session, test_user):
    app = FastAPI()
    app.include_router(amazon_router.router)
    app.dependency_overrides[amazon_router.get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: test_user
    return TestClient(app)


_seq = iter(range(1, 100_000))


def _item(db, user, member, imp, total, order=None, ship=None, charge=None, cat=None, name="Widget", asin="B000TEST01"):
    order = order or date(2026, 10, 1)
    row = models.AmazonOrderItem(
        user_id=user.id, member_id=member.id, import_id=imp.id, order_id=f"111-{next(_seq):07d}-0000001",
        line_no=1, order_date=order, ship_date=ship, product_name=name, quantity=1,
        item_total=Decimal(total), asin=asin, item_category_id=cat, charge_date=charge,
    )
    db.add(row)
    db.commit()
    return row


def _category(db, user, name, color="#112233"):
    c = models.Category(user_id=user.id, name=name, color=color, type=models.CategoryType.expense)
    db.add(c)
    db.commit()
    return c


def _card_txn(db, user, day, amount, merchant="AMZN Mktp US*2X4AB"):
    card = db.query(models.CreditCard).filter_by(user_id=user.id).first()
    if card is None:
        card = models.CreditCard(user_id=user.id, name="C", last_four="1111", credit_limit=Decimal("5000"),
                                 statement_day=1, due_day=20)
        db.add(card)
        db.commit()
    t = models.CreditCardTransaction(card_id=card.id, user_id=user.id, date=day, amount=Decimal(amount), merchant=merchant)
    db.add(t)
    db.commit()
    return t


def _months(client, **params):
    r = client.get("/amazon/summary", params={**RANGE, **params})
    assert r.status_code == 200, r.text
    return r.json()


def test_month_uses_charge_then_ship_then_order_date(client, db_session, test_user, member, imp):
    _item(db_session, test_user, member, imp, "10.00", order=date(2026, 9, 28), ship=date(2026, 10, 2), charge=date(2026, 11, 3))
    _item(db_session, test_user, member, imp, "20.00", order=date(2026, 9, 28), ship=date(2026, 10, 2))
    _item(db_session, test_user, member, imp, "40.00", order=date(2026, 9, 28))
    got = {m["month"]: Decimal(m["total"]) for m in _months(client)["months"]}
    assert got == {"2026-09": Decimal("40.00"), "2026-10": Decimal("20.00"), "2026-11": Decimal("10.00")}


def test_refunds_net_in_refund_month(client, db_session, test_user, member, imp):
    _item(db_session, test_user, member, imp, "50.00", order=date(2026, 10, 5))
    db_session.add(models.AmazonRefund(
        user_id=test_user.id, member_id=member.id, import_id=imp.id, order_id="x", line_no=0,
        amount=Decimal("15.00"), refund_date=date(2026, 11, 4)))
    db_session.commit()
    months = {m["month"]: m for m in _months(client)["months"]}
    assert Decimal(months["2026-10"]["total"]) == Decimal("50.00") and Decimal(months["2026-10"]["refunds"]) == 0
    assert Decimal(months["2026-11"]["total"]) == Decimal("-15.00") and Decimal(months["2026-11"]["refunds"]) == Decimal("15.00")


def test_by_member_and_by_type_totals_add_up_to_month_total(client, db_session, test_user, member, imp):
    other = models.HouseholdMember(user_id=test_user.id, name="Sam")
    db_session.add(other)
    db_session.commit()
    home = _category(db_session, test_user, "Home")
    _item(db_session, test_user, member, imp, "10.00", cat=home.id, asin="A1")
    _item(db_session, test_user, member, imp, "5.25", asin="A2")
    _item(db_session, test_user, other, imp, "7.00", cat=home.id, asin="A3")
    refund_order = db_session.query(models.AmazonOrderItem).filter_by(asin="A1").one().order_id
    db_session.add(models.AmazonRefund(
        user_id=test_user.id, member_id=member.id, import_id=imp.id, order_id=refund_order, line_no=0,
        asin="A1", amount=Decimal("4.00"), refund_date=date(2026, 10, 9)))
    db_session.commit()
    out = _months(client)
    m = out["months"][0]
    assert Decimal(m["total"]) == Decimal("18.25")
    assert sum(Decimal(x["total"]) for x in m["by_member"]) == Decimal(m["total"])
    assert sum(Decimal(x["total"]) for x in m["by_type"]) == Decimal(m["total"])
    types = {x["name"]: Decimal(x["total"]) for x in m["by_type"]}
    assert types == {"Home": Decimal("13.00"), "Uncategorized": Decimal("5.25")}
    assert next(x for x in m["by_type"] if x["name"] == "Uncategorized")["category_id"] is None
    assert {x["name"] for x in out["members"]} == {"Pat", "Sam"}


def test_coverage_excludes_whole_foods_and_prime(client, db_session, test_user, member, imp):
    t1 = _card_txn(db_session, test_user, date(2026, 10, 3), "30.00")
    _card_txn(db_session, test_user, date(2026, 10, 4), "10.00")  # unmatched Amazon charge
    _card_txn(db_session, test_user, date(2026, 10, 5), "99.00", merchant="WHOLE FOODS #1")
    _card_txn(db_session, test_user, date(2026, 10, 6), "14.99", merchant="AMAZON PRIME*AB12")
    _card_txn(db_session, test_user, date(2026, 10, 7), "-8.00")  # credit: excluded from denominator
    row = _item(db_session, test_user, member, imp, "30.00")
    row.matched_card_txn_id, row.charge_date = t1.id, date(2026, 10, 3)
    db_session.commit()
    cov = _months(client)["coverage"]
    assert Decimal(cov["amazon_charges_total"]) == Decimal("40.00")
    assert Decimal(cov["explained_total"]) == Decimal("30.00")
    assert Decimal(cov["percent"]) == Decimal("75.0")
    assert [(u["kind"], u["date"], Decimal(u["amount"]), u["description"]) for u in cov["unmatched"]] == [
        ("card", "2026-10-04", Decimal("10.00"), "AMZN Mktp US*2X4AB")]


def test_summary_refund_only_month_and_empty_member(client, db_session, test_user, member, imp):
    empty = models.HouseholdMember(user_id=test_user.id, name="Zed")
    db_session.add(empty)
    db_session.add(models.AmazonRefund(
        user_id=test_user.id, member_id=member.id, import_id=imp.id, order_id="x", line_no=0,
        amount=Decimal("6.00"), refund_date=date(2026, 10, 9)))
    db_session.commit()
    out = _months(client)
    assert [m["month"] for m in out["months"]] == ["2026-10"]
    assert out["months"][0]["by_type"][0]["name"] == "Uncategorized"
    by = {m["name"]: m for m in out["members"]}
    assert Decimal(by["Pat"]["total"]) == Decimal("-6.00") and by["Pat"]["last_import_date"] == "2026-11-20"
    assert Decimal(by["Zed"]["total"]) == 0 and by["Zed"]["last_import_date"] is None
    assert Decimal(by["Zed"]["monthly_average"]) == 0
    assert Decimal(by["Pat"]["monthly_average"]) == Decimal("-2.00")  # 3 full months


def test_summary_empty(client):
    out = _months(client)
    assert out["months"] == [] and out["members"] == []
    assert Decimal(out["coverage"]["percent"]) == 0


def test_items_endpoint_filters_and_owner_scoped(client, db_session, test_user, member, imp):
    home = _category(db_session, test_user, "Home")
    _item(db_session, test_user, member, imp, "5.00", cat=home.id, name="Small", asin="A1")
    _item(db_session, test_user, member, imp, "25.00", name="Big", asin="A2")
    _item(db_session, test_user, member, imp, "9.00", order=date(2026, 9, 3), name="Other month")
    got = client.get("/amazon/items", params={"month": "2026-10"}).json()
    assert [(i["product_name"], i["member_name"]) for i in got] == [("Big", "Pat"), ("Small", "Pat")]
    assert got[1]["category_name"] == "Home" and got[0]["category_id"] is None
    only = client.get("/amazon/items", params={"month": "2026-10", "category_id": home.id}).json()
    assert [i["product_name"] for i in only] == ["Small"]
    assert len(client.get("/amazon/items", params={"month": "2026-10", "member_id": member.id}).json()) == 2

    stranger = models.User(username="other", hashed_password="x", display_name="O")
    db_session.add(stranger)
    db_session.commit()
    sm = models.HouseholdMember(user_id=stranger.id, name="Eve")
    sc = _category(db_session, stranger, "Theirs")
    db_session.add(sm)
    db_session.commit()
    simp = models.AmazonImport(user_id=stranger.id, member_id=sm.id, file_kind="csv")
    db_session.add(simp)
    db_session.commit()
    _item(db_session, stranger, sm, simp, "999.00", name="Stranger item")
    assert [i["product_name"] for i in client.get("/amazon/items", params={"month": "2026-10"}).json()] == ["Big", "Small"]
    assert client.get("/amazon/items", params={"month": "2026-10", "member_id": sm.id}).status_code == 404
    assert client.get("/amazon/items", params={"month": "2026-10", "category_id": sc.id}).status_code == 404
    assert {m["month"]: Decimal(m["total"]) for m in _months(client)["months"]} == {
        "2026-09": Decimal("9.00"), "2026-10": Decimal("30.00")}
    assert client.get("/amazon/items", params={"month": "2026-13"}).status_code == 422


def test_refund_without_asin_takes_its_orders_single_type(client, db_session, test_user, member, imp):
    """Real refunds carry no ASIN: one typed like its order when every item
    in that order shares one type, else Uncategorized."""
    home = _category(db_session, test_user, "Home")
    toys = _category(db_session, test_user, "Toys")
    one_type = _item(db_session, test_user, member, imp, "30.00", cat=home.id, asin="A1")
    second = _item(db_session, test_user, member, imp, "5.00", cat=home.id, asin="A2")
    second.order_id, second.line_no = one_type.order_id, 2
    mixed = _item(db_session, test_user, member, imp, "20.00", cat=home.id, asin="A3")
    other = _item(db_session, test_user, member, imp, "8.00", cat=toys.id, asin="A4")
    other.order_id, other.line_no = mixed.order_id, 2
    for n, (order, amount) in enumerate(((one_type.order_id, "4.00"), (mixed.order_id, "3.00"))):
        db_session.add(models.AmazonRefund(
            user_id=test_user.id, member_id=member.id, import_id=imp.id, order_id=order, line_no=n,
            asin="", amount=Decimal(amount), refund_date=date(2026, 10, 9)))
    db_session.commit()
    types = {x["name"]: Decimal(x["total"]) for x in _months(client)["months"][0]["by_type"]}
    assert types == {"Home": Decimal("51.00"), "Toys": Decimal("8.00"), "Uncategorized": Decimal("-3.00")}


def test_monthly_average_uses_only_full_past_months_in_range(db_session, test_user, member, imp):
    """Sep 15 - Feb 28 seen on Dec 10: only Oct and Nov count (Sep is partial,
    Dec is still running, Jan-Feb haven't happened)."""
    from backend.services.amazon.summary import build_summary

    for day, total in ((date(2026, 9, 16), "100.00"), (date(2026, 10, 3), "30.00"),
                       (date(2026, 11, 3), "10.00"), (date(2026, 12, 3), "50.00")):
        _item(db_session, test_user, member, imp, total, order=day)
    out = build_summary(db_session, test_user.id, date(2026, 9, 15), date(2027, 2, 28), today=date(2026, 12, 10))
    assert out.members[0].monthly_average == Decimal("20.00")
    none_full = build_summary(db_session, test_user.id, date(2026, 10, 2), date(2026, 10, 30), today=date(2026, 12, 10))
    assert none_full.members[0].monthly_average is None


def test_summary_refuses_backwards_or_over_ten_year_ranges(client):
    assert client.get("/amazon/summary", params={"start": "2026-02-01", "end": "2026-01-01"}).status_code == 422
    assert client.get("/amazon/summary", params={"start": "2016-01-01", "end": "2026-01-02"}).status_code == 422
    assert client.get("/amazon/summary", params={"start": "2016-01-01", "end": "2026-01-01"}).status_code == 200
    assert client.get("/amazon/summary", params={"start": "2016-02-29", "end": "2026-02-28"}).status_code == 200


def _child(db, user, name, parent):
    c = models.Category(user_id=user.id, name=name, parent_id=parent.id, type=models.CategoryType.expense)
    db.add(c)
    db.commit()
    return c


def test_wants_totals_cover_descendants_net_of_refunds(db_session, test_user, member, imp):
    """Wants = items typed Wants or any descendant, net of refunds; others and untyped excluded."""
    from backend.services.amazon.summary import build_summary

    wants = _category(db_session, test_user, "Wants")
    shopping = _child(db_session, test_user, "Shopping", wants)
    deep = _child(db_session, test_user, "Gadgets", shopping)
    home = _category(db_session, test_user, "Home")
    other_wants = _category(db_session, test_user, "Wants Not")  # lookalike name is not Wants
    _item(db_session, test_user, member, imp, "30.00", order=date(2026, 10, 3), cat=shopping.id, asin="A1")
    _item(db_session, test_user, member, imp, "10.00", order=date(2026, 10, 4), cat=deep.id, asin="A2")
    _item(db_session, test_user, member, imp, "5.00", order=date(2026, 10, 5), cat=wants.id, asin="A3")
    _item(db_session, test_user, member, imp, "99.00", order=date(2026, 10, 6), cat=home.id, asin="A4")
    _item(db_session, test_user, member, imp, "77.00", order=date(2026, 10, 7), cat=other_wants.id, asin="A5")
    _item(db_session, test_user, member, imp, "11.00", order=date(2026, 10, 8), asin="A6")
    shop = _item(db_session, test_user, member, imp, "20.00", order=date(2026, 11, 3), cat=shopping.id, asin="A7")
    db_session.add(models.AmazonRefund(
        user_id=test_user.id, member_id=member.id, import_id=imp.id, order_id=shop.order_id, line_no=0,
        asin="A7", amount=Decimal("8.00"), refund_date=date(2026, 11, 9)))
    db_session.commit()
    out = build_summary(db_session, test_user.id, date(2026, 9, 1), date(2026, 11, 30), today=date(2026, 12, 10))
    by_month = {m.month: m.wants_total for m in out.months}
    assert by_month == {"2026-10": Decimal("45.00"), "2026-11": Decimal("12.00")}
    assert out.wants_total == Decimal("57.00")
    # Sep, Oct, Nov are full months: (0 + 45 + 12) / 3
    assert out.wants_monthly_average == Decimal("19.00")


def test_wants_zero_without_a_wants_category(db_session, test_user, member, imp):
    from backend.services.amazon.summary import build_summary

    home = _category(db_session, test_user, "Home")
    _item(db_session, test_user, member, imp, "30.00", order=date(2026, 10, 3), cat=home.id)
    out = build_summary(db_session, test_user.id, date(2026, 10, 1), date(2026, 10, 31), today=date(2026, 12, 10))
    assert out.wants_total is None and out.wants_monthly_average is None  # no Wants category: nothing to show
    assert [m.wants_total for m in out.months] == [0]


def test_wants_average_none_when_no_full_month(db_session, test_user, member, imp):
    from backend.services.amazon.summary import build_summary

    _category(db_session, test_user, "Wants")
    out = build_summary(db_session, test_user.id, date(2026, 12, 1), date(2026, 12, 31), today=date(2026, 12, 10))
    assert out.wants_total == 0 and out.wants_monthly_average is None


def test_wants_ignores_other_users_categories(db_session, test_user, member, imp):
    from backend.services.amazon.summary import build_summary

    stranger = models.User(username="stranger", hashed_password="x", display_name="S")
    db_session.add(stranger)
    db_session.commit()
    their_wants = _category(db_session, stranger, "Wants")
    _item(db_session, test_user, member, imp, "30.00", order=date(2026, 10, 3), cat=their_wants.id)
    out = build_summary(db_session, test_user.id, date(2026, 10, 1), date(2026, 10, 31), today=date(2026, 12, 10))
    assert out.wants_total is None
