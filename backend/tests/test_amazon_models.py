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
