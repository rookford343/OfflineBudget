"""Shipped-elsewhere detection (items sent to an address that is not the
buyer's home become Gifts). Invented addresses; none may leave the parser."""
import dataclasses
import json
from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import models
from backend.dependencies import get_current_user
from backend.routers import amazon as amazon_router
from backend.services.amazon import types as T
from backend.services.amazon.parse import parse_export

HEADER = "Order ID,Order Date,Ship Date,ASIN,Product Name,Quantity,Total Owed,Shipping Address\n"
HOME = "Pat Doe 100 Main St Apt 2 Springfield IN 46000 United States"
OTHER = "Sam Roe, 9 Elm Ave, Shelbyville, IN 46001"


def _file(*addresses):
    rows = [
        f'111-0000000-{n:07d},2026-12-01,2026-12-02,B00000{n:04d},Thing {n},1,5.00,"{addr}"'
        for n, addr in enumerate(addresses, 1)
    ]
    return (HEADER + "\n".join(rows) + "\n").encode()


def _flags(*addresses):
    items, _, _ = parse_export(_file(*addresses), "x.csv")
    return [i.shipped_elsewhere for i in items]


def test_single_home_flags_the_rare_address():
    assert _flags(*([HOME] * 19 + [OTHER])) == [False] * 19 + [True]


def test_home_normalization_ignores_case_and_punctuation():
    variant = "PAT DOE, 100 MAIN ST. APT 2,  Springfield, IN 46000, United States"
    assert _flags(*([HOME] * 12 + [variant] * 7 + [OTHER])) == [False] * 19 + [True]


def test_a_move_gives_two_home_addresses():
    old = "Pat Doe 5 Old Rd Muncie IN 47000"
    # 10 total: 5 old, 4 new, 1 other -- both >= 10% homes, 1 other is exactly 10% too
    flags = _flags(*([old] * 5 + [HOME] * 4 + [OTHER]))
    assert flags[:9] == [False] * 9
    # OTHER at exactly 10% counts as a home (threshold is >= 10%)
    assert flags[9] is False
    # but 1 in 11 is below 10%
    assert _flags(*([old] * 5 + [HOME] * 5 + [OTHER]))[10] is True


def test_empty_or_unavailable_address_is_never_elsewhere():
    assert _flags(*([HOME] * 18 + ["", "Not Available"])) == [False] * 20


def test_no_address_column_means_nothing_flagged():
    content = b"Order ID,Order Date,Product Name,Quantity,Total Owed\n111-0000000-0000001,2026-12-01,A,1,1.00\n"
    items, _, _ = parse_export(content, "x.csv")
    assert [i.shipped_elsewhere for i in items] == [False]


def test_address_never_present_on_items_or_preview_payload():
    content = _file(*([HOME] * 19 + [OTHER]))
    items, _, _ = parse_export(content, "x.csv")
    assert "elm" not in repr(items).lower() and "main st" not in repr(items).lower()
    assert "address" not in {f.name for f in dataclasses.fields(items[0])}
    from backend import schemas
    assert "address" not in "".join(schemas.AmazonItemIn.model_fields)


# --- typing order ---------------------------------------------------------

def _cat(db, user, name):
    c = models.Category(user_id=user.id, name=name, type=models.CategoryType.expense)
    db.add(c)
    db.commit()
    return c


def _item(db, user, name, asin=None, dept=None, elsewhere=True, line=1):
    m = db.query(models.HouseholdMember).first()
    if m is None:
        m = models.HouseholdMember(user_id=user.id, name="Pat")
        db.add(m)
        db.commit()
    imp = db.query(models.AmazonImport).first()
    if imp is None:
        imp = models.AmazonImport(user_id=user.id, member_id=m.id, file_kind="csv")
        db.add(imp)
        db.commit()
    it = models.AmazonOrderItem(
        user_id=user.id, member_id=m.id, import_id=imp.id, order_id="111-0000000-0000001",
        line_no=line, order_date=date(2026, 1, 5), product_name=name, asin=asin, department=dept,
        quantity=1, item_total=Decimal("5.00"), shipped_elsewhere=elsewhere,
    )
    db.add(it)
    db.commit()
    return it


def test_gifts_beats_keyword_and_department(db_session, test_user):
    gifts, ent = _cat(db_session, test_user, "Gifts"), _cat(db_session, test_user, "Entertainment")
    db_session.add(models.AmazonTypeRule(user_id=test_user.id, keyword="toy", category_id=ent.id))
    db_session.commit()
    it = _item(db_session, test_user, "Toy car", dept="Toys & Games")
    T.assign_types(db_session, test_user.id, [it])
    assert it.item_category_id == gifts.id


def test_asin_memory_beats_gifts(db_session, test_user):
    _cat(db_session, test_user, "Gifts")
    home = _cat(db_session, test_user, "Home")
    db_session.add(models.AmazonAsinType(user_id=test_user.id, asin="B000000001", category_id=home.id))
    db_session.commit()
    it = _item(db_session, test_user, "Lamp", asin="B000000001")
    T.assign_types(db_session, test_user.id, [it])
    assert it.item_category_id == home.id


def test_no_gifts_category_falls_through(db_session, test_user):
    ent = _cat(db_session, test_user, "Entertainment")
    db_session.add(models.AmazonTypeRule(user_id=test_user.id, keyword="toy", category_id=ent.id))
    db_session.commit()
    it = _item(db_session, test_user, "Toy car")
    T.assign_types(db_session, test_user.id, [it])
    assert it.item_category_id == ent.id


def test_not_shipped_elsewhere_ignores_gifts(db_session, test_user):
    _cat(db_session, test_user, "Gifts")
    it = _item(db_session, test_user, "Mystery", elsewhere=False)
    T.assign_types(db_session, test_user.id, [it])
    assert it.item_category_id is None


# --- router ---------------------------------------------------------------

@pytest.fixture()
def client(db_session, test_user):
    app = FastAPI()
    app.include_router(amazon_router.router)
    app.dependency_overrides[amazon_router.get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: test_user
    return TestClient(app)


@pytest.fixture()
def member(db_session, test_user):
    m = models.HouseholdMember(user_id=test_user.id, name="Pat")
    db_session.add(m)
    db_session.commit()
    return m


def _preview(client, member, content):
    r = client.post("/amazon/preview", data={"member_id": member.id}, files={"file": ("o.csv", content, "text/csv")})
    assert r.status_code == 200, r.text
    return r.json()


def _confirm(client, member, pv):
    return client.post("/amazon/confirm", json={
        "member_id": member.id, "file_kind": pv["file_kind"], "items": pv["items"], "refunds": pv["refunds"]})


def test_preview_carries_flag_without_address(client, member):
    pv = _preview(client, member, _file(*([HOME] * 19 + [OTHER])))
    assert [i["shipped_elsewhere"] for i in pv["items"]] == [False] * 19 + [True]
    blob = json.dumps(pv).lower()
    assert "elm ave" not in blob and "main st" not in blob


def test_confirm_stores_flag_and_types_gifts(client, member, db_session, test_user):
    gifts = _cat(db_session, test_user, "Gifts")
    pv = _preview(client, member, _file(*([HOME] * 19 + [OTHER])))
    assert _confirm(client, member, pv).status_code == 200
    rows = db_session.query(models.AmazonOrderItem).order_by(models.AmazonOrderItem.line_no).all()
    assert [r.shipped_elsewhere for r in rows] == [False] * 19 + [True]
    assert [r.item_category_id for r in rows][-1] == gifts.id


def test_reimport_updates_flag_and_types_still_untyped(client, member, db_session, test_user):
    pv = _preview(client, member, _file(*([HOME] * 19 + [OTHER])))
    for i in pv["items"]:
        i["shipped_elsewhere"] = False  # as imported before gift detection existed
    assert _confirm(client, member, pv).status_code == 200
    gifts = _cat(db_session, test_user, "Gifts")
    pv2 = _preview(client, member, _file(*([HOME] * 19 + [OTHER])))
    out = _confirm(client, member, pv2).json()
    rows = db_session.query(models.AmazonOrderItem).order_by(models.AmazonOrderItem.line_no).all()
    assert [r.shipped_elsewhere for r in rows] == [False] * 19 + [True]
    assert rows[-1].item_category_id == gifts.id
    assert all(r.item_category_id is None for r in rows[:-1])
    assert out["rows_updated"] == 1


def test_item_listings_expose_flag(client, member, db_session, test_user):
    pv = _preview(client, member, _file(*([HOME] * 19 + [OTHER])))
    _confirm(client, member, pv)
    untyped = client.get("/amazon/items/untyped").json()
    assert sum(1 for i in untyped if i["shipped_elsewhere"]) == 1
    month = client.get("/amazon/items", params={"month": "2026-12"}).json()
    assert sum(1 for i in month if i["shipped_elsewhere"]) == 1


def test_old_client_without_flag_cannot_reset_it(client, member, db_session, test_user):
    pv = _preview(client, member, _file(*([HOME] * 19 + [OTHER])))
    _confirm(client, member, pv)
    for i in pv["items"]:
        i.pop("shipped_elsewhere")  # an older client never sends the field
    _confirm(client, member, pv)
    rows = db_session.query(models.AmazonOrderItem).order_by(models.AmazonOrderItem.line_no).all()
    assert rows[-1].shipped_elsewhere is True
