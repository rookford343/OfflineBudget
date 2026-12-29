"""Amazon item typing: ASIN memory, keyword rules, department defaults, seeding."""
from datetime import date
from decimal import Decimal

import pytest

from backend import models
from backend.services.amazon import types as T


def _cat(db, user, name):
    c = models.Category(user_id=user.id, name=name, type=models.CategoryType.expense)
    db.add(c)
    db.commit()
    return c


def _items(db, user, specs):
    m = models.HouseholdMember(user_id=user.id, name="Pat")
    db.add(m)
    db.commit()
    imp = models.AmazonImport(user_id=user.id, member_id=m.id, file_kind="csv")
    db.add(imp)
    db.commit()
    out = []
    for i, (name, asin, dept) in enumerate(specs, 1):
        it = models.AmazonOrderItem(
            user_id=user.id, member_id=m.id, import_id=imp.id, order_id="111-0000000-0000001",
            line_no=i, order_date=date(2026, 1, 5), product_name=name, asin=asin,
            department=dept, quantity=1, item_total=Decimal("5.00"),
        )
        db.add(it)
        out.append(it)
    db.commit()
    return out


def _rule(db, user, kw, cat):
    db.add(models.AmazonTypeRule(user_id=user.id, keyword=kw, category_id=cat.id))
    db.commit()


def test_asin_memory_beats_rules(db_session, test_user):
    home, ent = _cat(db_session, test_user, "Home"), _cat(db_session, test_user, "Entertainment")
    _rule(db_session, test_user, "book", ent)
    db_session.add(models.AmazonAsinType(user_id=test_user.id, asin="B000000001", category_id=home.id))
    db_session.commit()
    (it,) = _items(db_session, test_user, [("Cook book", "B000000001", "Books")])
    T.assign_types(db_session, test_user.id, [it])
    assert it.item_category_id == home.id


def test_longest_keyword_wins(db_session, test_user):
    a, b = _cat(db_session, test_user, "Home"), _cat(db_session, test_user, "Pets")
    _rule(db_session, test_user, "dog", a)
    _rule(db_session, test_user, "dog food", b)
    (it,) = _items(db_session, test_user, [("Big DOG FOOD bag", None, None)])
    T.assign_types(db_session, test_user.id, [it])
    assert it.item_category_id == b.id


def test_department_default_after_rules(db_session, test_user):
    home, tech = _cat(db_session, test_user, "Home"), _cat(db_session, test_user, "Tech & Devices")
    _rule(db_session, test_user, "mug", home)
    mug, cable, other = _items(db_session, test_user, [
        ("Mug", None, "Electronics"), ("Cable", None, "electronics"), ("Gadget", None, "Misc.")])
    T.assign_types(db_session, test_user.id, [mug, cable, other])
    assert mug.item_category_id == home.id  # rule beats department
    assert cable.item_category_id == tech.id  # case-insensitive department
    assert other.item_category_id is None


def test_department_skipped_when_category_missing(db_session, test_user):
    (it,) = _items(db_session, test_user, [("Pan", None, "Kitchen")])
    T.assign_types(db_session, test_user.id, [it])
    assert it.item_category_id is None


def test_unknown_stays_none(db_session, test_user):
    (it,) = _items(db_session, test_user, [("Mystery thing", None, "Not Available")])
    T.assign_types(db_session, test_user.id, [it])
    assert it.item_category_id is None


def test_set_item_type_remembers_and_propagates(db_session, test_user):
    home = _cat(db_session, test_user, "Home")
    items = _items(db_session, test_user, [("A", "B000000002", None)] * 3)
    assert T.set_item_type(db_session, test_user.id, items[0].id, home.id) == 3
    assert all(i.item_category_id == home.id for i in items)
    memo = db_session.query(models.AmazonAsinType).filter_by(user_id=test_user.id, asin="B000000002").one()
    assert memo.category_id == home.id


def test_set_item_type_without_remember_only_changes_one(db_session, test_user):
    home = _cat(db_session, test_user, "Home")
    items = _items(db_session, test_user, [("A", "B000000003", None)] * 2)
    assert T.set_item_type(db_session, test_user.id, items[0].id, home.id, remember=False) == 1
    assert items[1].item_category_id is None
    assert db_session.query(models.AmazonAsinType).count() == 0


def test_set_item_type_rejects_foreign_category(db_session, test_user):
    other = models.User(username="other", hashed_password="x", display_name="Other")
    db_session.add(other)
    db_session.commit()
    foreign = _cat(db_session, other, "Home")
    (it,) = _items(db_session, test_user, [("A", "B000000004", None)])
    with pytest.raises(LookupError):
        T.set_item_type(db_session, test_user.id, it.id, foreign.id)


def test_seed_is_idempotent_and_skips_missing_categories(db_session, test_user):
    health = _cat(db_session, test_user, "Health")
    T.seed_default_rules(db_session, test_user.id)
    T.seed_default_rules(db_session, test_user.id)
    rules = db_session.query(models.AmazonTypeRule).filter_by(user_id=test_user.id).all()
    assert {r.keyword for r in rules} == {"vitamin", "supplement", "ibuprofen", "bandage"}
    assert all(r.category_id == health.id for r in rules)


def _other_user(db):
    other = models.User(username="other", hashed_password="x", display_name="Other")
    db.add(other)
    db.commit()
    return other


def test_assign_types_ignores_other_users_data(db_session, test_user):
    other = _other_user(db_session)
    # Only user B has categories, a rule and an ASIN memory; A has same-named Home only for dept.
    b_home, b_pets = _cat(db_session, other, "Home"), _cat(db_session, other, "Pets")
    _rule(db_session, other, "widget", b_pets)
    db_session.add(models.AmazonAsinType(user_id=other.id, asin="B000000009", category_id=b_home.id))
    db_session.commit()
    a_home = _cat(db_session, test_user, "Home")
    asin_item, rule_item, dept_item = _items(db_session, test_user, [
        ("Thing", "B000000009", None), ("Widget", None, None), ("Pan", None, "Kitchen")])
    T.assign_types(db_session, test_user.id, [asin_item, rule_item, dept_item])
    assert asin_item.item_category_id is None  # B's ASIN memory not used
    assert rule_item.item_category_id is None  # B's rule not used
    assert dept_item.item_category_id == a_home.id  # A's own category, not B's same-named one


def test_assign_types_skips_foreign_items(db_session, test_user):
    other = _other_user(db_session)
    _cat(db_session, test_user, "Home")
    (foreign,) = _items(db_session, other, [("Pan", None, "Kitchen")])
    T.assign_types(db_session, test_user.id, [foreign])
    assert foreign.item_category_id is None


def test_seed_ignores_other_users_categories(db_session, test_user):
    other = _other_user(db_session)
    _cat(db_session, other, "Health")
    T.seed_default_rules(db_session, test_user.id)
    assert db_session.query(models.AmazonTypeRule).filter_by(user_id=test_user.id).count() == 0


def test_set_item_type_rejects_foreign_item(db_session, test_user):
    other = _other_user(db_session)
    home = _cat(db_session, test_user, "Home")
    (foreign,) = _items(db_session, other, [("A", "B000000005", None)])
    with pytest.raises(LookupError):
        T.set_item_type(db_session, test_user.id, foreign.id, home.id)
    assert foreign.item_category_id is None


def test_set_item_type_propagation_leaves_other_users_items(db_session, test_user):
    other = _other_user(db_session)
    home = _cat(db_session, test_user, "Home")
    (mine,) = _items(db_session, test_user, [("A", "B000000006", None)])
    (theirs,) = _items(db_session, other, [("A", "B000000006", None)])
    assert T.set_item_type(db_session, test_user.id, mine.id, home.id) == 1
    assert theirs.item_category_id is None
    assert db_session.query(models.AmazonAsinType).filter_by(user_id=other.id).count() == 0


def test_set_item_type_does_not_touch_other_users_memory(db_session, test_user):
    other = _other_user(db_session)
    b_home = _cat(db_session, other, "Home")
    a_home = _cat(db_session, test_user, "Home")
    db_session.add(models.AmazonAsinType(user_id=other.id, asin="B000000007", category_id=b_home.id))
    db_session.commit()
    (mine,) = _items(db_session, test_user, [("A", "B000000007", None)])
    T.set_item_type(db_session, test_user.id, mine.id, a_home.id)
    theirs = db_session.query(models.AmazonAsinType).filter_by(user_id=other.id).one()
    assert theirs.category_id == b_home.id
    assert db_session.query(models.AmazonAsinType).filter_by(user_id=test_user.id).one().category_id == a_home.id


def test_seed_not_blocked_by_other_users_rules(db_session, test_user):
    other = _other_user(db_session)
    b_health = _cat(db_session, other, "Health")
    _rule(db_session, other, "vitamin", b_health)
    a_health = _cat(db_session, test_user, "Health")
    T.seed_default_rules(db_session, test_user.id)
    mine = db_session.query(models.AmazonTypeRule).filter_by(user_id=test_user.id, keyword="vitamin").one()
    assert mine.category_id == a_health.id
