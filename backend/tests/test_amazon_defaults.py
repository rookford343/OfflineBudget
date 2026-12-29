"""Real Amazon department values, new default keyword rules, startup re-seeding."""
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from backend import models
from backend.services.amazon import types as T

DEPT_CASES = {
    "Toy": "Entertainment", "Baby Product": "Necessities", "Office Product": "Shopping",
    "Paperback": "Entertainment", "Hardcover": "Entertainment", "Board book": "Entertainment",
    "Kindle Edition": "Entertainment", "Lawn & Patio": "Home", "Patio, Lawn & Garden": "Home",
    "toy": "Entertainment", "BABY PRODUCT": "Necessities", "Kitchen": "Home",
}
RULE_CASES = {
    "toy": "Entertainment", "toys": "Entertainment", "kids": "Entertainment", "building": "Entertainment",
    "breastfeeding": "Necessities", "necklace": "Shopping", "jewelry": "Shopping", "chain": "Shopping",
    "storage": "Home", "organizer": "Home", "outdoor": "Home",
}
NAMES = ("Entertainment", "Necessities", "Shopping", "Home", "Gifts", "Health", "Pets")


def _cats(db, user):
    out = {}
    for n in NAMES:
        c = models.Category(user_id=user.id, name=n, type=models.CategoryType.expense)
        db.add(c)
        out[n] = c
    db.commit()
    return out


def _import(db, user):
    m = models.HouseholdMember(user_id=user.id, name="Pat")
    db.add(m)
    db.commit()
    imp = models.AmazonImport(user_id=user.id, member_id=m.id, file_kind="csv")
    db.add(imp)
    db.commit()
    return m, imp


def _item(db, user, m, imp, line, name, dept=None, cat=None, elsewhere=False):
    it = models.AmazonOrderItem(
        user_id=user.id, member_id=m.id, import_id=imp.id, order_id="111-0000000-0000001", line_no=line,
        order_date=date(2026, 1, 5), product_name=name, department=dept, quantity=1,
        item_total=Decimal("5.00"), item_category_id=cat, shipped_elsewhere=elsewhere,
    )
    db.add(it)
    db.commit()
    return it


@pytest.mark.parametrize("dept,cat", DEPT_CASES.items())
def test_real_department_values(db_session, test_user, dept, cat):
    cats = _cats(db_session, test_user)
    m, imp = _import(db_session, test_user)
    it = _item(db_session, test_user, m, imp, 1, "zzz", dept=dept)
    T.assign_types(db_session, test_user.id, [it])
    assert it.item_category_id == cats[cat].id


def test_default_rules_seeded_for_new_keywords(db_session, test_user):
    cats = _cats(db_session, test_user)
    T.seed_default_rules(db_session, test_user.id)
    rules = {r.keyword: r.category_id for r in db_session.query(models.AmazonTypeRule)}
    for kw, cat in RULE_CASES.items():
        assert rules[kw] == cats[cat].id, kw
    for banned in ("party", "birthday", "decorations", "christmas", "gift", "women"):
        assert banned not in rules


def test_startup_seeding_adds_rules_and_types_only_untyped(db_session, test_user):
    cats = _cats(db_session, test_user)
    m, imp = _import(db_session, test_user)
    untyped = _item(db_session, test_user, m, imp, 1, "Wooden toy blocks")
    typed = _item(db_session, test_user, m, imp, 2, "Wooden toy train", cat=cats["Health"].id)
    other = _item(db_session, test_user, m, imp, 3, "Mystery thing")
    # a user rule for the same keyword must survive untouched
    db_session.add(models.AmazonTypeRule(user_id=test_user.id, keyword="toy", category_id=cats["Pets"].id))
    db_session.commit()
    added, typed_n = T.seed_existing_users(db_session)
    db_session.refresh(untyped)
    assert untyped.item_category_id == cats["Pets"].id  # user's own toy rule wins
    assert db_session.get(models.AmazonOrderItem, typed.id).item_category_id == cats["Health"].id
    assert other.item_category_id is None
    assert typed_n == 1
    toy_rules = db_session.query(models.AmazonTypeRule).filter_by(user_id=test_user.id, keyword="toy").all()
    assert len(toy_rules) == 1 and toy_rules[0].category_id == cats["Pets"].id
    # idempotent
    count = db_session.query(models.AmazonTypeRule).count()
    assert T.seed_existing_users(db_session) == (0, 0)
    assert db_session.query(models.AmazonTypeRule).count() == count
    assert added > 0


def test_startup_seeding_skips_users_without_amazon_imports(db_session, test_user):
    _cats(db_session, test_user)
    assert T.seed_existing_users(db_session) == (0, 0)
    assert db_session.query(models.AmazonTypeRule).count() == 0


def test_startup_seeding_logs_counts_only(db_session, test_user, caplog):
    import logging
    cats = _cats(db_session, test_user)
    m, imp = _import(db_session, test_user)
    _item(db_session, test_user, m, imp, 1, "Secret Widget")
    with caplog.at_level(logging.INFO):
        T.seed_existing_users(db_session)
    assert "Secret Widget" not in caplog.text and cats


def test_startup_wiring_gated_and_off_under_test(monkeypatch):
    import backend.main as main
    from backend.config import settings

    assert settings.AMAZON_RETYPE_ON_STARTUP is False
    calls = []
    for name in ("create_tables", "upgrade_schema", "upgrade_categories"):
        monkeypatch.setattr(main, name, lambda: None)
    monkeypatch.setattr(main.os, "makedirs", lambda *a, **k: None)
    monkeypatch.setattr(main.settings, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(main, "_run_amazon_retype", lambda: calls.append(1))
    with TestClient(main.app):
        pass
    assert calls == []
    monkeypatch.setattr(main.settings, "AMAZON_RETYPE_ON_STARTUP", True)
    with TestClient(main.app):
        pass
    assert calls == [1]

    def boom():
        raise RuntimeError("x")

    monkeypatch.setattr(main, "_run_amazon_retype", boom)
    with TestClient(main.app) as c:
        assert c.get("/api/health").status_code == 200


def test_deleted_seeded_rule_is_never_resurrected(db_session, test_user):
    _cats(db_session, test_user)
    m, imp = _import(db_session, test_user)
    T.seed_default_rules(db_session, test_user.id)  # first import: v1 + v2
    assert test_user.amazon_rules_seeded_version == T.DEFAULT_RULES_VERSION
    for kw in ("toy", "baby"):
        db_session.query(models.AmazonTypeRule).filter_by(user_id=test_user.id, keyword=kw).delete()
    db_session.commit()
    assert T.seed_existing_users(db_session) == (0, 0)
    T.seed_default_rules(db_session, test_user.id)
    kws = {r.keyword for r in db_session.query(models.AmazonTypeRule)}
    assert "toy" not in kws and "baby" not in kws


def test_user_without_record_gets_only_new_version_once(db_session, test_user, monkeypatch):
    cats = _cats(db_session, test_user)
    _import(db_session, test_user)
    assert test_user.amazon_rules_seeded_version is None
    added, _ = T.seed_existing_users(db_session)
    kws = {r.keyword for r in db_session.query(models.AmazonTypeRule)}
    assert kws == {kw for by in [T._DEFAULT_RULES_BY_VERSION[2]] for k in by.values() for kw in k}
    assert added == len(kws) and "baby" not in kws
    db_session.query(models.AmazonTypeRule).filter_by(keyword="toy").delete()
    db_session.commit()
    assert T.seed_existing_users(db_session) == (0, 0)
    # a future version adds just its own keywords, once
    monkeypatch.setitem(T._DEFAULT_RULES_BY_VERSION, 3, {"Pets": ("leash",)})
    monkeypatch.setattr(T, "DEFAULT_RULES_VERSION", 3)
    assert T.seed_existing_users(db_session) == (1, 0)
    assert T.seed_existing_users(db_session) == (0, 0)
    leash = db_session.query(models.AmazonTypeRule).filter_by(keyword="leash").one()
    assert leash.category_id == cats["Pets"].id
    assert db_session.query(models.AmazonTypeRule).filter_by(keyword="toy").count() == 0
