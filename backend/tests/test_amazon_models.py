"""Amazon order-history tables: dedupe constraint and import cascade."""
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from backend import models


def _member(db, user):
    m = models.HouseholdMember(user_id=user.id, name="Pat")
    db.add(m)
    db.commit()
    return m


def _import(db, user, member):
    imp = models.AmazonImport(
        user_id=user.id, member_id=member.id, file_kind="csv",
        rows_read=2, rows_added=2, rows_updated=0, rows_skipped=0,
    )
    db.add(imp)
    db.commit()
    return imp


def _item(user, member, imp, order_id="111-0000000-0000001", line_no=1):
    return models.AmazonOrderItem(
        user_id=user.id, member_id=member.id, import_id=imp.id,
        order_id=order_id, line_no=line_no, order_date=date(2026, 1, 5),
        product_name="Widget", quantity=1, item_total=Decimal("9.99"),
    )


def test_tables_exist_and_dedupe_constraint(db_session, test_user):
    member = _member(db_session, test_user)
    imp = _import(db_session, test_user, member)
    db_session.add(_item(test_user, member, imp))
    db_session.commit()
    db_session.add(_item(test_user, member, imp))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
    # a different line_no is fine
    db_session.add(_item(test_user, member, imp, line_no=2))
    db_session.commit()


def test_import_delete_cascades_items_and_refunds(db_session, test_user):
    member = _member(db_session, test_user)
    imp = _import(db_session, test_user, member)
    db_session.add(_item(test_user, member, imp))
    db_session.add(models.AmazonRefund(
        user_id=test_user.id, member_id=member.id, import_id=imp.id,
        order_id="111-0000000-0000001", asin="B000TEST01",
        amount=Decimal("4.50"), refund_date=date(2026, 1, 20),
    ))
    db_session.commit()
    db_session.delete(imp)
    db_session.commit()
    assert db_session.query(models.AmazonOrderItem).count() == 0
    assert db_session.query(models.AmazonRefund).count() == 0


def test_type_rule_and_asin_type_unique(db_session, test_user):
    cat = models.Category(user_id=test_user.id, name="Shopping", type=models.CategoryType.expense)
    db_session.add(cat)
    db_session.commit()
    db_session.add(models.AmazonTypeRule(user_id=test_user.id, keyword="vitamin", category_id=cat.id))
    db_session.add(models.AmazonAsinType(user_id=test_user.id, asin="B000TEST01", category_id=cat.id))
    db_session.commit()
    db_session.add(models.AmazonTypeRule(user_id=test_user.id, keyword="vitamin", category_id=cat.id))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
    db_session.add(models.AmazonAsinType(user_id=test_user.id, asin="B000TEST01", category_id=cat.id))
    with pytest.raises(IntegrityError):
        db_session.commit()


# --- Deleting what an Amazon row points at must never be blocked ----------
# A bank-sync removal deletes card/checking rows in one commit; a blocked
# delete would fail the whole sync. Amazon rows are context only, so their
# links are cleared (or the rule removed) instead.

def _card_txn(db, user, card):
    t = models.CreditCardTransaction(user_id=user.id, card_id=card.id, date=date(2026, 1, 6),
                                     amount=Decimal("9.99"), merchant="AMZN Mktp US")
    db.add(t)
    db.commit()
    return t


def test_deleting_matched_card_txn_clears_item_and_refund_links(db_session, test_user, test_card):
    member = _member(db_session, test_user)
    imp = _import(db_session, test_user, member)
    t = _card_txn(db_session, test_user, test_card)
    item = _item(test_user, member, imp)
    item.matched_card_txn_id = t.id
    refund = models.AmazonRefund(user_id=test_user.id, member_id=member.id, import_id=imp.id,
                                 order_id="111-0000000-0000001", line_no=0, amount=Decimal("1.00"),
                                 refund_date=date(2026, 1, 9), matched_card_txn_id=t.id)
    db_session.add_all([item, refund])
    db_session.commit()
    db_session.delete(t)
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(models.AmazonOrderItem, item.id).matched_card_txn_id is None
    assert db_session.get(models.AmazonRefund, refund.id).matched_card_txn_id is None


def test_deleting_matched_checking_txn_clears_item_link(db_session, test_user, test_account):
    member = _member(db_session, test_user)
    imp = _import(db_session, test_user, member)
    t = models.Transaction(user_id=test_user.id, account_id=test_account.id, date=date(2026, 1, 6),
                           amount=Decimal("-9.99"), description="AMAZON.COM", is_actual=True)
    db_session.add(t)
    db_session.commit()
    item = _item(test_user, member, imp)
    item.matched_txn_id = t.id
    db_session.add(item)
    db_session.commit()
    db_session.delete(t)
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(models.AmazonOrderItem, item.id).matched_txn_id is None


def test_deleting_category_removes_rules_and_clears_item_types(db_session, test_user):
    member = _member(db_session, test_user)
    imp = _import(db_session, test_user, member)
    cat = models.Category(user_id=test_user.id, name="Toys", type=models.CategoryType.expense)
    db_session.add(cat)
    db_session.commit()
    item = _item(test_user, member, imp)
    item.item_category_id = cat.id
    db_session.add_all([
        item,
        models.AmazonTypeRule(user_id=test_user.id, keyword="lego", category_id=cat.id),
        models.AmazonAsinType(user_id=test_user.id, asin="B000TEST01", category_id=cat.id),
    ])
    db_session.commit()
    db_session.delete(cat)
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(models.AmazonOrderItem, item.id).item_category_id is None
    assert db_session.query(models.AmazonTypeRule).count() == 0
    assert db_session.query(models.AmazonAsinType).count() == 0


# --- Startup migration: old-shape Amazon tables ----------------------------
# The shapes the tables first shipped with: no ON DELETE on the links,
# amazon_refunds without line_no, amazon_order_items without department.
OLD_AMAZON_SCHEMA = (
    """CREATE TABLE amazon_imports (
        id INTEGER NOT NULL, user_id INTEGER NOT NULL, member_id INTEGER NOT NULL,
        imported_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, file_kind VARCHAR(8) NOT NULL,
        rows_read INTEGER NOT NULL, rows_added INTEGER NOT NULL, rows_updated INTEGER NOT NULL,
        rows_skipped INTEGER NOT NULL, PRIMARY KEY (id),
        FOREIGN KEY(user_id) REFERENCES users (id), FOREIGN KEY(member_id) REFERENCES household_members (id))""",
    """CREATE TABLE amazon_type_rules (
        id INTEGER NOT NULL, user_id INTEGER NOT NULL, keyword VARCHAR(64) NOT NULL,
        category_id INTEGER NOT NULL, PRIMARY KEY (id), UNIQUE (user_id, keyword),
        FOREIGN KEY(user_id) REFERENCES users (id), FOREIGN KEY(category_id) REFERENCES categories (id))""",
    """CREATE TABLE amazon_asin_types (
        id INTEGER NOT NULL, user_id INTEGER NOT NULL, asin VARCHAR(16) NOT NULL,
        category_id INTEGER NOT NULL, PRIMARY KEY (id), UNIQUE (user_id, asin),
        FOREIGN KEY(user_id) REFERENCES users (id), FOREIGN KEY(category_id) REFERENCES categories (id))""",
    """CREATE TABLE amazon_order_items (
        id INTEGER NOT NULL, user_id INTEGER NOT NULL, member_id INTEGER NOT NULL,
        import_id INTEGER NOT NULL, order_id VARCHAR(32) NOT NULL, line_no INTEGER NOT NULL,
        order_date DATE NOT NULL, ship_date DATE, asin VARCHAR(16), product_name VARCHAR(512) NOT NULL,
        quantity INTEGER NOT NULL, item_total NUMERIC(14, 2) NOT NULL, payment_last4 VARCHAR(4),
        item_category_id INTEGER, matched_card_txn_id INTEGER, matched_txn_id INTEGER, charge_date DATE,
        PRIMARY KEY (id), UNIQUE (user_id, member_id, order_id, line_no),
        FOREIGN KEY(user_id) REFERENCES users (id), FOREIGN KEY(member_id) REFERENCES household_members (id),
        FOREIGN KEY(import_id) REFERENCES amazon_imports (id) ON DELETE CASCADE,
        FOREIGN KEY(item_category_id) REFERENCES categories (id),
        FOREIGN KEY(matched_card_txn_id) REFERENCES credit_card_transactions (id),
        FOREIGN KEY(matched_txn_id) REFERENCES transactions (id))""",
    """CREATE TABLE amazon_refunds (
        id INTEGER NOT NULL, user_id INTEGER NOT NULL, member_id INTEGER NOT NULL,
        import_id INTEGER NOT NULL, order_id VARCHAR(32) NOT NULL, asin VARCHAR(16),
        amount NUMERIC(14, 2) NOT NULL, refund_date DATE NOT NULL, matched_card_txn_id INTEGER,
        PRIMARY KEY (id), UNIQUE (user_id, member_id, order_id, asin, refund_date, amount),
        FOREIGN KEY(user_id) REFERENCES users (id), FOREIGN KEY(member_id) REFERENCES household_members (id),
        FOREIGN KEY(import_id) REFERENCES amazon_imports (id) ON DELETE CASCADE,
        FOREIGN KEY(matched_card_txn_id) REFERENCES credit_card_transactions (id))""",
)
AMAZON_TABLES = ("amazon_imports", "amazon_type_rules", "amazon_asin_types", "amazon_order_items", "amazon_refunds")


def _old_shape_engine(tmp_path):
    """A file DB, FKs on like production: every current table, with the five
    Amazon tables swapped for their first-shipped shapes."""
    from sqlalchemy import create_engine, event, text

    from backend.database import Base

    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")

    @event.listens_for(eng, "connect")
    def _fk(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    Base.metadata.create_all(bind=eng)
    with eng.connect() as conn:
        for table in ("amazon_refunds", "amazon_order_items", "amazon_asin_types", "amazon_type_rules", "amazon_imports"):
            conn.execute(text(f"DROP TABLE {table}"))
        for ddl in OLD_AMAZON_SCHEMA:
            conn.execute(text(ddl))
        conn.commit()
    return eng


def _start_app_against(eng, monkeypatch):
    """What main._lifespan runs at startup, pointed at `eng`."""
    import backend.database as database_module

    monkeypatch.setattr(database_module, "engine", eng)
    database_module.create_tables()
    database_module.upgrade_schema()


def _shape(eng, table):
    from sqlalchemy import text

    with eng.connect() as conn:
        cols = {r[1] for r in conn.execute(text(f"PRAGMA table_info({table})"))}
        fks = {(r[3], r[2], r[6]) for r in conn.execute(text(f"PRAGMA foreign_key_list({table})"))}
    return cols, fks


def test_startup_brings_empty_old_amazon_tables_to_final_shape(tmp_path, monkeypatch):
    from sqlalchemy.orm import sessionmaker

    eng = _old_shape_engine(tmp_path)
    _start_app_against(eng, monkeypatch)

    for table in AMAZON_TABLES:
        model = models.Base.metadata.tables[table]
        cols, fks = _shape(eng, table)
        assert {c.name for c in model.columns} <= cols, table
        assert fks == {(fk.parent.name, fk.column.table.name, fk.ondelete or "NO ACTION")
                       for fk in model.foreign_keys}, table
    assert ("matched_card_txn_id", "credit_card_transactions", "SET NULL") in _shape(eng, "amazon_order_items")[1]
    assert ("category_id", "categories", "CASCADE") in _shape(eng, "amazon_type_rules")[1]
    assert "department" in _shape(eng, "amazon_order_items")[0]
    assert "line_no" in _shape(eng, "amazon_refunds")[0]

    # Running startup again leaves the final shape alone.
    _start_app_against(eng, monkeypatch)
    assert "line_no" in _shape(eng, "amazon_refunds")[0]

    # The migrated DB lets a matched card charge and a typed category be deleted.
    db = sessionmaker(bind=eng)()
    try:
        user = models.User(username="u", hashed_password="x", display_name="U")
        db.add(user)
        db.commit()
        member = _member(db, user)
        imp = _import(db, user, member)
        card = models.CreditCard(user_id=user.id, name="C", credit_limit=Decimal("100"), statement_day=1, due_day=20)
        cat = models.Category(user_id=user.id, name="Toys", type=models.CategoryType.expense)
        db.add_all([card, cat])
        db.commit()
        t = _card_txn(db, user, card)
        item = _item(user, member, imp)
        item.matched_card_txn_id, item.item_category_id = t.id, cat.id
        db.add_all([item, models.AmazonTypeRule(user_id=user.id, keyword="lego", category_id=cat.id)])
        db.commit()
        db.delete(t)
        db.delete(cat)
        db.commit()
        db.expire_all()
        row = db.get(models.AmazonOrderItem, item.id)
        assert (row.matched_card_txn_id, row.item_category_id) == (None, None)
        assert db.query(models.AmazonTypeRule).count() == 0
    finally:
        db.close()
        eng.dispose()


def test_startup_never_drops_an_amazon_table_holding_rows(tmp_path, monkeypatch):
    from sqlalchemy import text

    from sqlalchemy.orm import sessionmaker

    eng = _old_shape_engine(tmp_path)
    db = sessionmaker(bind=eng)()
    user = models.User(username="u", hashed_password="x", display_name="U")
    db.add(user)
    db.commit()
    cat = models.Category(user_id=user.id, name="Toys", type=models.CategoryType.expense)
    db.add(cat)
    db.commit()
    _import(db, user, _member(db, user))  # id 1, for the refund row below
    db.close()
    with eng.connect() as conn:
        conn.execute(text("INSERT INTO amazon_type_rules (user_id, keyword, category_id) VALUES (1, 'lego', 1)"))
        conn.execute(text("INSERT INTO amazon_refunds (user_id, member_id, import_id, order_id, amount, refund_date)"
                          " VALUES (1, 1, 1, 'o', 4, '2026-12-20')"))
        conn.commit()
    _start_app_against(eng, monkeypatch)
    with eng.connect() as conn:
        assert conn.execute(text("SELECT keyword FROM amazon_type_rules")).scalars().all() == ["lego"]
        assert conn.execute(text("SELECT COUNT(*) FROM amazon_refunds")).scalar() == 1
    # The empty ones were still brought up to date.
    assert ("category_id", "categories", "CASCADE") in _shape(eng, "amazon_asin_types")[1]
    assert ("category_id", "categories", "NO ACTION") in _shape(eng, "amazon_type_rules")[1]
    eng.dispose()
