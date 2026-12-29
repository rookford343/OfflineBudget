"""Amazon 3-year retention: cutoff math, import filtering, purge, startup and schedule. Invented data."""
import logging
import tempfile
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from backend import models
from backend.main import _run_amazon_purge as REAL_RUN_PURGE  # the conftest fixture stubs main's name
from backend.services.amazon import retention
from backend.services.amazon.retention import AMAZON_RETENTION_YEARS, amazon_cutoff, purge_old_amazon_data
from backend.tests.test_amazon_router import _category, _preview, make_client

@pytest.fixture()
def member(db_session, test_user):
    m = models.HouseholdMember(user_id=test_user.id, name="Pat")
    db_session.add(m)
    db_session.commit()
    return m


@pytest.fixture()
def client(db_session, test_user):
    return make_client(db_session, test_user)


TODAY = date(2026, 12, 29)
OLD = date(2020, 1, 15)
NEW = date(2026, 12, 1)


def test_retention_is_three_years():
    assert AMAZON_RETENTION_YEARS == 3


@pytest.mark.parametrize("today,expected", [
    (date(2026, 12, 29), date(2023, 12, 29)),
    (date(2028, 2, 29), date(2025, 2, 28)),   # Feb 29 -> Feb 28 (2025 is not a leap year)
    (date(2027, 3, 1), date(2024, 3, 1)),
    (date(2024, 2, 29), date(2021, 2, 28)),
])
def test_cutoff(today, expected):
    assert amazon_cutoff(today) == expected


def _row(order_id, d, name="Widget"):
    return f"{order_id},{d.isoformat()},{d.isoformat()},{name},1,10.00,B000TEST01,Kitchen"


def test_preview_drops_old_rows_and_counts_them(client, member):
    pv = _preview(client, member, _row("111-0000000-0000001", OLD), _row("111-0000000-0000002", NEW))
    assert [i["order_id"] for i in pv["items"]] == ["111-0000000-0000002"]
    st = pv["stats"]
    assert (st["items"], st["too_old"], st["skipped"]) == (1, 1, 0)


def _imp(db, user, member):
    imp = models.AmazonImport(user_id=user.id, member_id=member.id, file_kind="csv",
                              rows_read=0, rows_added=0, rows_updated=0, rows_skipped=0)
    db.add(imp)
    db.flush()
    return imp


def _item(db, user, member, imp, order_id, d):
    it = models.AmazonOrderItem(
        user_id=user.id, member_id=member.id, import_id=imp.id, order_id=order_id, line_no=0,
        order_date=d, ship_date=d, asin="B000TEST01", product_name="Widget", quantity=1,
        item_total=Decimal("10.00"))
    db.add(it)
    return it


def _refund(db, user, member, imp, order_id, d):
    r = models.AmazonRefund(user_id=user.id, member_id=member.id, import_id=imp.id, order_id=order_id,
                            line_no=0, asin="B000TEST01", amount=Decimal("4.00"), refund_date=d)
    db.add(r)
    return r


def test_confirm_ignores_old_rows_even_if_posted(client, member, db_session):
    body = {
        "member_id": member.id, "since": None, "file_kind": "csv",
        "items": [
            {"order_id": "111-0000000-0000001", "line_no": 0, "order_date": OLD.isoformat(),
             "ship_date": OLD.isoformat(), "product_name": "Old", "quantity": 1, "item_total": "10.00"},
            {"order_id": "111-0000000-0000002", "line_no": 0, "order_date": NEW.isoformat(),
             "ship_date": NEW.isoformat(), "product_name": "New", "quantity": 1, "item_total": "10.00"},
        ],
        "refunds": [
            {"order_id": "111-0000000-0000001", "line_no": 0, "amount": "4.00", "refund_date": OLD.isoformat()},
            {"order_id": "111-0000000-0000002", "line_no": 0, "amount": "4.00", "refund_date": NEW.isoformat()},
        ],
    }
    r = client.post("/amazon/confirm", json=body)
    assert r.status_code == 200, r.text
    assert [i.order_id for i in db_session.query(models.AmazonOrderItem)] == ["111-0000000-0000002"]
    assert [x.order_id for x in db_session.query(models.AmazonRefund)] == ["111-0000000-0000002"]
    assert r.json()["rows_added"] == 1


def test_purge_deletes_only_old_rows_keeps_rules_and_rematches(db_session, test_user, member, test_card):
    cat = _category(db_session, test_user, "Home")
    imp = _imp(db_session, test_user, member)
    old_item = _item(db_session, test_user, member, imp, "111-0000000-0000001", OLD)
    new_item = _item(db_session, test_user, member, imp, "111-0000000-0000002", NEW)
    _refund(db_session, test_user, member, imp, "111-0000000-0000001", OLD)
    _refund(db_session, test_user, member, imp, "111-0000000-0000002", NEW)
    db_session.add(models.AmazonTypeRule(user_id=test_user.id, keyword="widget", category_id=cat.id))
    db_session.add(models.AmazonAsinType(user_id=test_user.id, asin="B000TEST01", category_id=cat.id))
    # A charge stale-claimed by the old item must be released and re-matched to the new one.
    charge = models.CreditCardTransaction(user_id=test_user.id, card_id=test_card.id, date=date(2026, 12, 2),
                                          amount=Decimal("10.00"), merchant="AMZN Mktp US")
    db_session.add(charge)
    db_session.commit()
    old_item.matched_card_txn_id = charge.id
    db_session.commit()
    new_id = new_item.id

    assert purge_old_amazon_data(db_session, TODAY) == (1, 1)

    assert [i.id for i in db_session.query(models.AmazonOrderItem)] == [new_id]
    assert [r.order_id for r in db_session.query(models.AmazonRefund)] == ["111-0000000-0000002"]
    assert db_session.query(models.AmazonTypeRule).count() == 1
    assert db_session.query(models.AmazonAsinType).count() == 1
    assert db_session.query(models.AmazonImport).count() == 1
    db_session.refresh(new_item)
    assert new_item.matched_card_txn_id == charge.id


def test_purge_nothing_old_is_a_noop(db_session, test_user, member):
    imp = _imp(db_session, test_user, member)
    _item(db_session, test_user, member, imp, "111-0000000-0000002", NEW)
    db_session.commit()
    assert purge_old_amazon_data(db_session, TODAY) == (0, 0)
    assert db_session.query(models.AmazonOrderItem).count() == 1


def test_purge_covers_all_users_and_logs_counts_only(db_session, test_user, member, caplog):
    other = models.User(username="otheruser", hashed_password="x", display_name="Other")
    db_session.add(other)
    db_session.flush()
    other_member = models.HouseholdMember(user_id=other.id, name="Sam")
    db_session.add(other_member)
    db_session.flush()
    for u, m in ((test_user, member), (other, other_member)):
        imp = _imp(db_session, u, m)
        _item(db_session, u, m, imp, "111-0000000-0000001", OLD)
    db_session.commit()
    with caplog.at_level(logging.INFO):
        assert purge_old_amazon_data(db_session, TODAY) == (2, 0)
    assert "Widget" not in caplog.text


def test_startup_purges_and_survives_failure(monkeypatch):
    import backend.main as main

    calls = []
    for name in ("create_tables", "upgrade_schema", "upgrade_categories"):
        monkeypatch.setattr(main, name, lambda: None)
    monkeypatch.setattr(main.os, "makedirs", lambda *a, **k: None)
    monkeypatch.setattr(main.settings, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(main.settings, "AMAZON_PURGE_ON_STARTUP", True)
    monkeypatch.setattr(main, "_run_amazon_purge", lambda: calls.append(1))
    with TestClient(main.app):
        pass
    assert calls == [1]

    def boom():
        calls.append(2)
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(main, "_run_amazon_purge", boom)
    with TestClient(main.app) as c:  # startup must not raise
        assert c.get("/api/health").status_code == 200
    assert calls == [1, 2]

    monkeypatch.setattr(main.settings, "AMAZON_PURGE_ON_STARTUP", False)
    with TestClient(main.app):
        pass
    assert calls == [1, 2]  # flag off: purge not called


def test_run_amazon_purge_opens_session_and_purges(monkeypatch, db_session):
    import backend.main as main

    seen = []
    monkeypatch.setattr(main, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(main, "purge_old_amazon_data", lambda db, today: seen.append((db, today)) or (0, 0))
    REAL_RUN_PURGE()
    assert seen and seen[0][0] is db_session and seen[0][1] == date.today()


def test_scheduler_registers_daily_purge_job():
    import backend.main as main

    jobs = [j for j in main._scheduler.get_jobs() if j.func is REAL_RUN_PURGE]
    assert len(jobs) == 1
    fields = {f.name: str(f) for f in jobs[0].trigger.fields}
    assert (fields["hour"], fields["minute"]) == ("3", "30")


def test_module_exports():
    assert retention.AMAZON_RETENTION_YEARS == 3


def test_tests_never_bind_to_the_live_database():
    """conftest points DATABASE_URL at a temp file; fails if that override is removed."""
    from pathlib import Path

    from backend.database import engine

    repo = Path(__file__).resolve().parents[2]
    live = {(repo / "data" / "budget.db").resolve(), (repo / "backend" / "data" / "budget.db").resolve(),
            (Path.cwd() / "data" / "budget.db").resolve()}
    assert Path(engine.url.database).resolve() not in live
    assert Path(tempfile.gettempdir()).resolve() in Path(engine.url.database).resolve().parents


def test_purge_on_startup_is_off_under_test():
    from backend.config import settings

    assert settings.AMAZON_PURGE_ON_STARTUP is False


def test_purge_one_users_rematch_failure_does_not_skip_the_rest(db_session, test_user, member, monkeypatch, caplog):
    other = models.User(username="otheruser2", hashed_password="x", display_name="Other")
    db_session.add(other)
    db_session.flush()
    other_member = models.HouseholdMember(user_id=other.id, name="Sam")
    db_session.add(other_member)
    db_session.flush()
    for u, m in ((test_user, member), (other, other_member)):
        _item(db_session, u, m, _imp(db_session, u, m), "111-0000000-0000001", OLD)
    db_session.commit()
    seen = []

    def flaky(db, user_id, *a, **k):
        seen.append(user_id)
        if user_id == min(test_user.id, other.id):
            raise RuntimeError("boom Secret Widget")

    monkeypatch.setattr(retention, "rematch", flaky)
    with caplog.at_level(logging.INFO):
        assert purge_old_amazon_data(db_session, TODAY) == (2, 0)  # no raise
    assert sorted(seen) == sorted([test_user.id, other.id])
    assert "Secret Widget" not in caplog.text and "1 user" in caplog.text
