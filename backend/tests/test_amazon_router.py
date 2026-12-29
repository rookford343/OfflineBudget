"""Amazon router: preview/confirm, history, item types, rules. Invented data."""
from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from backend import models
from backend.dependencies import get_current_user
from backend.routers import amazon as amazon_router
from backend.routers import household_members as members_router

HEADER = "Order ID,Order Date,Ship Date,Product Name,Quantity,Total Owed,ASIN,Department\n"


def make_client(db, user):
    app = FastAPI()
    app.include_router(amazon_router.router)
    app.include_router(members_router.router)
    app.dependency_overrides[amazon_router.get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def csv_file(*rows):
    return {"file": ("orders.csv", (HEADER + "\n".join(rows) + "\n").encode(), "text/csv")}


@pytest.fixture()
def member(db_session, test_user):
    m = models.HouseholdMember(user_id=test_user.id, name="Pat")
    db_session.add(m)
    db_session.commit()
    return m


@pytest.fixture()
def client(db_session, test_user):
    return make_client(db_session, test_user)


def _category(db, user, name):
    c = models.Category(user_id=user.id, name=name, type=models.CategoryType.expense)
    db.add(c)
    db.commit()
    return c


def _preview(client, member, *rows):
    r = client.post("/amazon/preview", data={"member_id": member.id}, files=csv_file(*rows))
    assert r.status_code == 200, r.text
    return r.json()


def _confirm(client, member, preview, since=None):
    return client.post("/amazon/confirm", json={
        "member_id": member.id, "since": since, "file_kind": preview["file_kind"],
        "items": preview["items"], "refunds": preview["refunds"],
    })


ROWS = (
    "111-0000000-0000001,2026-12-01,2026-12-02,Widget,1,10.00,B000TEST01,Kitchen",
    "111-0000000-0000001,2026-12-01,,Gadget,2,5.50,B000TEST02,Toys",
    "111-0000000-0000002,2026-12-05,2026-12-06,Paper Towel Pack,1,20.00,B000TEST03,",
)


def test_preview_then_confirm_roundtrip(client, member):
    pv = _preview(client, member, *ROWS)
    assert pv["file_kind"] == "csv"
    st = pv["stats"]
    assert (st["orders"], st["items"], st["refunds"], st["new_items"], st["existing_items"]) == (2, 3, 0, 3, 0)
    assert (st["first_date"], st["last_date"], Decimal(st["total"])) == ("2026-12-01", "2026-12-05", Decimal("35.50"))
    r = _confirm(client, member, pv)
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["rows_added"], out["rows_updated"], out["rows_skipped"]) == (3, 0, 0)
    assert out["member_name"] == "Pat"
    hist = client.get("/amazon/imports").json()
    assert [h["id"] for h in hist] == [out["id"]]
    assert hist[0]["rows_added"] == 3


def test_department_stored_and_types_assigned(client, member, db_session, test_user):
    _category(db_session, test_user, "Home")
    pv = _preview(client, member, *ROWS)
    _confirm(client, member, pv)
    items = db_session.query(models.AmazonOrderItem).order_by(models.AmazonOrderItem.id).all()
    assert [i.department for i in items] == ["Kitchen", "Toys", None]
    home = db_session.query(models.Category).filter_by(name="Home").one()
    assert items[0].item_category_id == home.id  # department default
    assert items[2].item_category_id == home.id  # seeded "paper towel" rule


def test_reimport_is_idempotent_and_updates_unshipped(client, member, db_session, test_user, test_card):
    _confirm(client, member, _preview(client, member, *ROWS))
    again = _preview(client, member, *ROWS)
    assert again["stats"]["existing_items"] == 3
    out = _confirm(client, member, again).json()
    assert (out["rows_added"], out["rows_updated"], out["rows_skipped"]) == (0, 0, 3)
    shipped = (
        "111-0000000-0000001,2026-12-01,2026-12-02,Widget,1,10.00,B000TEST01,Kitchen",
        "111-0000000-0000001,2026-12-01,2026-12-08,Gadget,2,6.00,B000TEST02,Toys",
    )
    charge = models.CreditCardTransaction(user_id=test_user.id, card_id=test_card.id, date=date(2026, 12, 9),
                                          amount=Decimal("6.00"), merchant="AMZN Mktp US")
    db_session.add(charge)
    db_session.commit()
    out = _confirm(client, member, _preview(client, member, *shipped)).json()
    assert (out["rows_added"], out["rows_updated"], out["rows_skipped"]) == (0, 1, 1)
    row = db_session.query(models.AmazonOrderItem).filter_by(line_no=1, order_id="111-0000000-0000001").one()
    assert row.ship_date == date(2026, 12, 8)
    assert row.item_total == Decimal("6.00")
    # The newly shipped line is matched to its charge on that same confirm.
    assert (row.matched_card_txn_id, row.charge_date) == (charge.id, date(2026, 12, 9))
    assert db_session.query(models.AmazonOrderItem).count() == 3


def test_since_filter_keeps_30_day_overlap(client, member, db_session):
    rows = (
        "111-0000000-0000010,2026-10-01,2026-10-02,Old,1,1.00,B0000000A1,",
        "111-0000000-0000011,2026-11-20,2026-11-21,Overlap,1,2.00,B0000000A2,",
        "111-0000000-0000012,2026-12-10,2026-12-11,New,1,3.00,B0000000A3,",
    )
    out = _confirm(client, member, _preview(client, member, *rows), since="2026-12-15").json()
    assert (out["rows_added"], out["rows_skipped"]) == (2, 1)
    names = {i.product_name for i in db_session.query(models.AmazonOrderItem)}
    assert names == {"Overlap", "New"}


def test_identical_refunds_are_distinct_and_reimport_skips(client, member, db_session):
    pv = _preview(client, member, *ROWS)
    refund = {"order_id": "111-0000000-0000001", "asin": None, "amount": "4.00", "refund_date": "2026-12-20"}
    body = {"member_id": member.id, "items": pv["items"],
            "refunds": [{**refund, "line_no": 0}, {**refund, "line_no": 1}]}
    r = client.post("/amazon/confirm", json=body)
    assert r.status_code == 200, r.text
    rows = db_session.query(models.AmazonRefund).order_by(models.AmazonRefund.line_no).all()
    assert [(x.line_no, x.asin) for x in rows] == [(0, ""), (1, "")]
    out = client.post("/amazon/confirm", json=body).json()
    assert db_session.query(models.AmazonRefund).count() == 2
    assert out["rows_skipped"] == 3 + 2


def test_reassign_and_member_delete_guard(client, member, db_session, test_user):
    other = models.HouseholdMember(user_id=test_user.id, name="Sam")
    db_session.add(other)
    db_session.commit()
    imp_id = _confirm(client, member, _preview(client, member, *ROWS)).json()["id"]
    assert client.delete(f"/household-members/{member.id}").status_code == 409
    r = client.patch(f"/amazon/imports/{imp_id}", json={"member_id": other.id})
    assert r.status_code == 200 and r.json()["member_name"] == "Sam"
    assert {i.member_id for i in db_session.query(models.AmazonOrderItem)} == {other.id}
    assert client.delete(f"/household-members/{member.id}").status_code == 204
    assert client.delete(f"/household-members/{other.id}").status_code == 409
    assert client.delete(f"/amazon/imports/{imp_id}").status_code == 204
    assert db_session.query(models.AmazonOrderItem).count() == 0
    assert client.delete(f"/household-members/{other.id}").status_code == 204


def test_item_type_patch_and_rules_crud(client, member, db_session, test_user):
    cat = _category(db_session, test_user, "Gifts")
    _confirm(client, member, _preview(client, member, *ROWS))
    item = db_session.query(models.AmazonOrderItem).filter_by(product_name="Widget").one()
    r = client.patch(f"/amazon/items/{item.id}", json={"category_id": cat.id})
    assert r.status_code == 200 and r.json() == {"changed": 1}
    db_session.refresh(item)
    assert item.item_category_id == cat.id

    r = client.post("/amazon/rules", json={"keyword": "  Gizmo ", "category_id": cat.id})
    assert r.status_code == 201 and r.json()["keyword"] == "gizmo"
    assert client.post("/amazon/rules", json={"keyword": "GIZMO", "category_id": cat.id}).status_code == 409
    for bad in ("", "   ", "x" * 65):
        assert client.post("/amazon/rules", json={"keyword": bad, "category_id": cat.id}).status_code == 422
    assert "gizmo" in [x["keyword"] for x in client.get("/amazon/rules").json()]
    assert client.delete(f"/amazon/rules/{r.json()['id']}").status_code == 204
    assert "gizmo" not in [x["keyword"] for x in client.get("/amazon/rules").json()]


def test_last_import_date(client, member):
    assert client.get(f"/amazon/last-import?member_id={member.id}").json() == {"order_date": None}
    _confirm(client, member, _preview(client, member, *ROWS))
    assert client.get(f"/amazon/last-import?member_id={member.id}").json() == {"order_date": "2026-12-05"}


def test_rematch_endpoint(client, member):
    r = client.post("/amazon/rematch")
    assert r.status_code == 200
    assert set(r.json()) == {"matched_shipments", "unmatched_shipments", "matched_refunds"}


def test_refund_table_rebuilt_from_old_schema():
    import backend.database as database_module

    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with eng.connect() as conn:
        conn.execute(text("""
            CREATE TABLE amazon_refunds (
                id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, member_id INTEGER NOT NULL,
                import_id INTEGER NOT NULL, order_id VARCHAR(32) NOT NULL, asin VARCHAR(16),
                amount NUMERIC(14,2) NOT NULL, refund_date DATE NOT NULL, matched_card_txn_id INTEGER,
                UNIQUE (user_id, member_id, order_id, asin, refund_date, amount)
            )
        """))
        conn.commit()
    database_module.rebuild_amazon_tables_if_old(eng)
    with eng.connect() as conn:
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(amazon_refunds)"))}
        assert "line_no" in cols
        # identical refunds on one order now coexist
        for n in (0, 1):
            conn.execute(text(
                "INSERT INTO amazon_refunds (user_id, member_id, import_id, order_id, line_no, asin, amount, refund_date)"
                " VALUES (1, 1, 1, 'o', :n, '', 4, '2026-12-20')"), {"n": n})
        conn.commit()
    database_module.rebuild_amazon_tables_if_old(eng)  # idempotent: new shape untouched
    with eng.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM amazon_refunds")).scalar() == 2


def test_refund_table_with_rows_is_not_dropped():
    import backend.database as database_module

    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with eng.connect() as conn:
        conn.execute(text("CREATE TABLE amazon_refunds (id INTEGER PRIMARY KEY, order_id TEXT)"))
        conn.execute(text("INSERT INTO amazon_refunds (order_id) VALUES ('o')"))
        conn.commit()
    database_module.rebuild_amazon_tables_if_old(eng)
    with eng.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM amazon_refunds")).scalar() == 1


REFUND_HEADER = "Order ID,Refund Amount,Refund Date,Reversal Status\n"


def _refund_preview(client, member, body):
    files = {"file": ("refunds.csv", (REFUND_HEADER + body).encode(), "text/csv")}
    r = client.post("/amazon/preview", data={"member_id": member.id}, files=files)
    assert r.status_code == 200, r.text
    return r.json()


def test_pending_refund_completing_later_neither_duplicates_nor_loses(client, member, db_session):
    first = "111-1,$5.00,2026-12-16,Pending\n111-1,$6.00,2026-12-17,Completed\n"
    assert _confirm(client, member, _refund_preview(client, member, first)).status_code == 200
    later = first.replace("Pending", "Completed")
    assert _confirm(client, member, _refund_preview(client, member, later)).status_code == 200
    got = sorted((r.line_no, r.amount) for r in db_session.query(models.AmazonRefund))
    assert got == [(0, Decimal("5.00")), (1, Decimal("6.00"))]


def test_unshipped_item_missing_from_a_later_file_is_removed(client, member, db_session):
    """An unshipped line that a later export of the same order no longer has
    (it was cancelled) stops counting as spend. Shipped lines, and orders the
    new file doesn't mention, are kept."""
    rows = ROWS + ("111-0000000-0000003,2026-12-07,,Pending Thing,1,7.00,B000TEST04,",)
    _confirm(client, member, _preview(client, member, *rows))
    later = (
        "111-0000000-0000001,2026-12-01,2026-12-02,Widget,1,10.00,B000TEST01,Kitchen",  # Gadget cancelled
        "111-0000000-0000002,2026-12-05,2026-12-06,Paper Towel Pack,1,20.00,B000TEST03,",
    )
    assert _confirm(client, member, _preview(client, member, *later)).status_code == 200
    names = sorted(i.product_name for i in db_session.query(models.AmazonOrderItem))
    assert names == ["Paper Towel Pack", "Pending Thing", "Widget"]
    # A shipped line absent from a later file is history, not a cancellation.
    only_gone = ("111-0000000-0000001,2026-12-01,2026-12-02,Other Line,1,1.00,B000TEST05,",)
    db_session.query(models.AmazonOrderItem).filter_by(product_name="Widget").update({"line_no": 5})
    db_session.commit()
    _confirm(client, member, _preview(client, member, *only_gone))
    assert "Widget" in {i.product_name for i in db_session.query(models.AmazonOrderItem)}


def test_preview_reports_skipped_rows(client, member):
    pv = _preview(client, member, ROWS[0], "111-0000000-0000009,not a date,,Broken,1,1.00,B000TEST09,")
    assert pv["stats"]["items"] == 1 and pv["stats"]["skipped"] == 1


def test_confirm_key_clash_from_a_double_submit_is_409(client, member, db_session, monkeypatch):
    """Two confirms of the same file racing: the second's insert hits the
    dedupe key. It answers 409 with a clear message and saves nothing."""
    pv = _preview(client, member, *ROWS)

    def other_request_committed_first(db, user_id, added):
        db.execute(text(
            "INSERT INTO amazon_order_items (user_id, member_id, import_id, order_id, line_no, order_date,"
            " product_name, quantity, item_total) SELECT user_id, member_id, import_id, order_id, line_no,"
            " order_date, product_name, quantity, item_total FROM amazon_order_items LIMIT 1"))

    monkeypatch.setattr(amazon_router, "assign_types", other_request_committed_first)
    r = _confirm(client, member, pv)
    assert r.status_code == 409
    assert "already" in r.json()["detail"]
    assert db_session.query(models.AmazonOrderItem).count() == 0
    assert db_session.query(models.AmazonImport).count() == 0


# --- apply a rule to existing items ------------------------------------------

def _seed_items(db, user, member, specs):
    """specs: (name, asin, category_id|None). Invented data."""
    imp = models.AmazonImport(user_id=user.id, member_id=member.id, file_kind="csv")
    db.add(imp)
    db.commit()
    out = []
    for n, (name, asin, cat) in enumerate(specs, 1):
        it = models.AmazonOrderItem(
            user_id=user.id, member_id=member.id, import_id=imp.id, order_id="111-0000000-0000009",
            line_no=n, order_date=date(2026, 12, n), ship_date=date(2026, 12, n), product_name=name,
            asin=asin, quantity=1, item_total=Decimal(n), item_category_id=cat,
        )
        db.add(it)
        out.append(it)
    db.commit()
    return out


def _rule(db, user, kw, cat):
    r = models.AmazonTypeRule(user_id=user.id, keyword=kw, category_id=cat.id)
    db.add(r)
    db.commit()
    return r


def test_rule_preview_and_apply_untyped_only(client, member, db_session, test_user):
    pets, home = _category(db_session, test_user, "Pets"), _category(db_session, test_user, "Home")
    untyped, typed, other = _seed_items(db_session, test_user, member, [
        ("Big DOG Bed", "A1", None), ("Dog toy", "A2", home.id), ("Lamp", "A3", None),
    ])
    rule = _rule(db_session, test_user, "dog", pets)
    pv = client.get(f"/amazon/rules/{rule.id}/preview")
    assert pv.status_code == 200
    assert pv.json() == {"untyped_matches": 1, "typed_matches": 1}
    r = client.post(f"/amazon/rules/{rule.id}/apply")
    assert r.json() == {"matched": 1, "changed": 1}
    for i in (untyped, typed, other):
        db_session.refresh(i)
    assert (untyped.item_category_id, typed.item_category_id, other.item_category_id) == (pets.id, home.id, None)


def test_rule_apply_include_typed_skips_remembered_asin(client, member, db_session, test_user):
    pets, home = _category(db_session, test_user, "Pets"), _category(db_session, test_user, "Home")
    free, pinned = _seed_items(db_session, test_user, member, [
        ("Dog toy", "A2", home.id), ("Dog leash", "A4", home.id),
    ])
    db_session.add(models.AmazonAsinType(user_id=test_user.id, asin="A4", category_id=home.id))
    db_session.commit()
    rule = _rule(db_session, test_user, "dog", pets)
    assert client.get(f"/amazon/rules/{rule.id}/preview").json()["typed_matches"] == 1
    r = client.post(f"/amazon/rules/{rule.id}/apply", params={"include_typed": "true"})
    assert r.json() == {"matched": 1, "changed": 1}
    db_session.refresh(free)
    db_session.refresh(pinned)
    assert (free.item_category_id, pinned.item_category_id) == (pets.id, home.id)


def test_rule_apply_and_preview_are_owner_scoped(client, member, db_session, test_user):
    pets = _category(db_session, test_user, "Pets")
    rule = _rule(db_session, test_user, "dog", pets)
    stranger = models.User(username="stranger", hashed_password="x", display_name="S")
    db_session.add(stranger)
    db_session.commit()
    assert client.get(f"/amazon/rules/{rule.id}/preview").status_code == 200  # route exists for the owner
    foreign = make_client(db_session, stranger)
    assert foreign.post(f"/amazon/rules/{rule.id}/apply").status_code == 404
    assert foreign.get(f"/amazon/rules/{rule.id}/preview").status_code == 404


# --- untyped review ---------------------------------------------------------

def test_untyped_items_sorted_filtered_and_owner_scoped(client, member, db_session, test_user):
    cat = _category(db_session, test_user, "Home")
    other = models.HouseholdMember(user_id=test_user.id, name="Sam")
    db_session.add(other)
    db_session.commit()
    _seed_items(db_session, test_user, member, [
        ("Zeta", "A1", None), ("alpha", "A2", None), ("Typed", "A3", cat.id), ("Mid", "A4", None),
    ])
    _seed_items(db_session, test_user, other, [("Sam thing", "A9", None)])
    # another user's untyped item never appears
    stranger = models.User(username="stranger", hashed_password="x", display_name="S")
    db_session.add(stranger)
    db_session.commit()
    sm = models.HouseholdMember(user_id=stranger.id, name="X")
    db_session.add(sm)
    db_session.commit()
    _seed_items(db_session, stranger, sm, [("Secret", "S1", None)])

    def names(**params):
        r = client.get("/amazon/items/untyped", params=params)
        assert r.status_code == 200, r.text
        return [i["product_name"] for i in r.json()]

    assert names() == ["Mid", "alpha", "Zeta", "Sam thing"]  # largest first; ties by id
    assert names(sort="amount") == ["Mid", "alpha", "Zeta", "Sam thing"]
    assert names(sort="date") == ["Mid", "alpha", "Zeta", "Sam thing"]  # newest first
    assert names(sort="name") == ["alpha", "Mid", "Sam thing", "Zeta"]
    assert names(member_id=other.id) == ["Sam thing"]
    assert client.get("/amazon/items/untyped", params={"member_id": sm.id}).status_code == 404
    assert client.get("/amazon/items/untyped", params={"sort": "bogus"}).status_code == 422
    first = client.get("/amazon/items/untyped").json()[0]
    assert {"id", "member_name", "order_date", "product_name", "item_total", "asin", "department"} <= first.keys()


def test_saving_a_type_drops_same_asin_items_from_untyped(client, member, db_session, test_user):
    cat = _category(db_session, test_user, "Home")
    first, _twin, _lone = _seed_items(db_session, test_user, member, [
        ("Soap", "A1", None), ("Soap again", "A1", None), ("Lamp", "A2", None),
    ])
    assert len(client.get("/amazon/items/untyped").json()) == 3
    client.patch(f"/amazon/items/{first.id}", json={"category_id": cat.id, "remember": True})
    assert [i["product_name"] for i in client.get("/amazon/items/untyped").json()] == ["Lamp"]
