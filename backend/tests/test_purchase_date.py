"""Purchase dates: captured from Plaid (authorized_date) and SimpleFIN
(transacted_at), used only by the Daily view. Posting-date money logic stays
byte-identical. All figures are invented."""
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import models, schemas
from backend.dependencies import get_current_user, get_db
from backend.routers import spending as spending_router_module
from backend.services.bank_sync_service import sync_connection
from backend.services.import_service import run_import
from backend.services.plaid_sync_service import sync_plaid_connection
from backend.services.simplefin_client import SimpleFinTransaction, fetch_transactions
from backend.services.spending_variable import effective_day
from backend.tests.test_bank_sync_service import _make_connection
from backend.tests.test_plaid_sync_service import _client, _make_plaid_connection, _page, _patched, _t

TODAY = date(2026, 11, 15)


@pytest.fixture()
def client(db_session, test_user):
    app = FastAPI()
    app.include_router(spending_router_module.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: test_user
    return TestClient(app)


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(spending_router_module, "_today", lambda: TODAY)


def _spend(db, user, account, posted, amount, purchased=None, desc="Spend"):
    db.add(models.Transaction(
        user_id=user.id, account_id=account.id, date=posted, purchase_date=purchased,
        amount=Decimal(str(-amount)), description=desc))
    db.commit()


def _daily(client, start, end, by_purchase_date=False):
    params = {"start": start.isoformat(), "end": end.isoformat()}
    if by_purchase_date:
        params["by_purchase_date"] = "true"
    r = client.get("/spending/daily", params=params)
    assert r.status_code == 200, r.text
    return {e["date"]: Decimal(e["total"]) for e in r.json()}


# ── capture ──────────────────────────────────────────────────────────────────

def test_plaid_import_sets_purchase_date_from_authorized_date(db_session):
    user, checking, savings, card, conn = _make_plaid_connection(db_session)
    client = _client([_page(added=[
        _t("t1", "p-chk", date(2026, 4, 6), "-12.34", "COFFEE SHOP", authorized=date(2026, 4, 4)),
        _t("t2", "p-card", date(2026, 4, 7), "-45.00", "GROCERY MART", authorized=date(2026, 4, 5)),
        _t("t3", "p-chk", date(2026, 4, 7), "-8.00", "NO AUTH DATE"),
    ])])
    with _patched(client):
        sync_plaid_connection(db_session, conn)
    rows = {t.external_id: t for t in db_session.query(models.Transaction).all()}
    assert rows["plaid:t1"].purchase_date == date(2026, 4, 4)
    assert rows["plaid:t1"].date == date(2026, 4, 6)
    assert rows["plaid:t3"].purchase_date is None
    assert db_session.query(models.CreditCardTransaction).one().purchase_date == date(2026, 4, 5)


def test_plaid_modified_updates_purchase_date(db_session):
    user, checking, savings, card, conn = _make_plaid_connection(db_session)
    txn = models.Transaction(user_id=user.id, account_id=checking.id, date=date(2026, 4, 6),
                             amount=Decimal("-10.00"), description="CAFE", is_actual=True,
                             external_id="plaid:m1")
    ct = models.CreditCardTransaction(user_id=user.id, card_id=card.id, date=date(2026, 4, 6),
                                      amount=Decimal("20.00"), merchant="STORE", external_id="plaid:m2")
    db_session.add_all([txn, ct])
    db_session.commit()
    client = _client([_page(modified=[
        _t("m1", "p-chk", date(2026, 4, 6), "-10.00", "CAFE", authorized=date(2026, 4, 3)),
        _t("m2", "p-card", date(2026, 4, 6), "-20.00", "STORE", authorized=date(2026, 4, 2)),
    ])])
    with _patched(client):
        sync_plaid_connection(db_session, conn)
    db_session.refresh(txn)
    db_session.refresh(ct)
    assert txn.purchase_date == date(2026, 4, 3)
    assert ct.purchase_date == date(2026, 4, 2)


def test_plaid_modified_leaves_user_edited_purchase_date(db_session):
    user, checking, savings, card, conn = _make_plaid_connection(db_session)
    txn = models.Transaction(user_id=user.id, account_id=checking.id, date=date(2026, 4, 6),
                             purchase_date=date(2026, 4, 5), amount=Decimal("-10.00"), description="CAFE",
                             notes="my note", is_actual=True, external_id="plaid:m1")
    db_session.add(txn)
    db_session.commit()
    client = _client([_page(modified=[
        _t("m1", "p-chk", date(2026, 4, 6), "-10.00", "CAFE", authorized=date(2026, 4, 3))])])
    with _patched(client):
        sync_plaid_connection(db_session, conn)
    db_session.refresh(txn)
    assert txn.purchase_date == date(2026, 4, 5)


def test_simplefin_posted_sets_purchase_date_from_transacted_at(db_session):
    user, account, connection, link = _make_connection(db_session)
    txns = [
        SimpleFinTransaction(id="s1", posted=datetime(2026, 8, 5, 12), amount=Decimal("-4.50"),
                             description="Meijer", transacted=datetime(2026, 8, 2, 15)),
        SimpleFinTransaction(id="s2", posted=datetime(2026, 8, 5, 12), amount=Decimal("-6.50"),
                             description="Other"),
    ]
    with patch("backend.services.bank_sync_service.decrypt", return_value="https://access.url"), \
         patch("backend.services.bank_sync_service.fetch_transactions", return_value=(txns, Decimal("47.10"), None)):
        sync_connection(db_session, connection)
    rows = {t.external_id: t for t in db_session.query(models.Transaction).all()}
    assert rows["s1"].purchase_date == date(2026, 8, 2)
    assert rows["s2"].purchase_date is None


def test_simplefin_fetch_parses_transacted_at_for_posted_only():
    ts = int(datetime(2026, 8, 2, 15).timestamp())
    resp = MagicMock()
    resp.raise_for_status = lambda: None
    resp.json.return_value = {"accounts": [{"id": "a", "balance": "1.00", "transactions": [
        {"id": "1", "posted": int(datetime(2026, 8, 5, 12).timestamp()), "transacted_at": ts,
         "amount": "-1.00", "description": "X"},
        {"id": "2", "posted": int(datetime(2026, 8, 5, 12).timestamp()), "transacted_at": 0,
         "amount": "-1.00", "description": "Y"},
        {"id": "3", "posted": 0, "transacted_at": ts, "pending": True, "amount": "-1.00", "description": "Z"},
    ]}]}
    with patch("backend.services.simplefin_client.httpx.get", return_value=resp):
        txns, _, _ = fetch_transactions("https://u:p@bridge.simplefin.org/simplefin", "a", datetime(2026, 8, 1))
    by_id = {t.id: t for t in txns}
    assert by_id["1"].transacted == datetime.fromtimestamp(ts)
    assert by_id["2"].transacted is None
    assert by_id["3"].transacted is None


def test_csv_rows_have_no_purchase_date(db_session, test_user, test_account):
    run_import(db_session, test_user, [schemas.ImportConfirmRow(
        date=date(2026, 4, 1), description="CSV ROW", amount=Decimal("-5.00"))],
        account_id=test_account.id, card_id=None)
    assert db_session.query(models.Transaction).one().purchase_date is None


# ── effective day ────────────────────────────────────────────────────────────

def test_effective_day_rule():
    mk = lambda p, d: models.Transaction(date=d, purchase_date=p)  # noqa: E731
    assert effective_day(mk(None, date(2026, 5, 4))) == date(2026, 5, 4)
    assert effective_day(mk(date(2026, 5, 2), date(2026, 5, 4))) == date(2026, 5, 2)
    assert effective_day(mk(date(2026, 5, 9), date(2026, 5, 4))) == date(2026, 5, 4)


# ── Daily endpoints ──────────────────────────────────────────────────────────

def test_daily_default_buckets_by_posting_date(client, db_session, test_user, test_account):
    _spend(db_session, test_user, test_account, date(2026, 11, 2), 30, purchased=date(2026, 10, 31))  # posted Mon, bought Sat
    out = _daily(client, date(2026, 10, 30), date(2026, 11, 4))
    assert out["2026-11-02"] == 30
    assert out["2026-10-31"] == 0


def test_daily_by_purchase_date_flag(client, db_session, test_user, test_account):
    _spend(db_session, test_user, test_account, date(2026, 11, 2), 30, purchased=date(2026, 10, 31))
    out = _daily(client, date(2026, 10, 30), date(2026, 11, 4), by_purchase_date=True)
    assert out["2026-10-31"] == 30
    assert out["2026-11-02"] == 0


def test_daily_uses_purchase_date(client, db_session, test_user, test_account):
    _spend(db_session, test_user, test_account, date(2026, 11, 2), 30, purchased=date(2026, 10, 31))  # Mon / Sat
    _spend(db_session, test_user, test_account, date(2026, 11, 3), 5)
    out = _daily(client, date(2026, 10, 30), date(2026, 11, 4), by_purchase_date=True)
    assert out["2026-10-31"] == 30
    assert out["2026-11-02"] == 0
    assert out["2026-11-03"] == 5


def test_daily_month_boundary_purchase_31st_posted_2nd(client, db_session, test_user, test_account):
    _spend(db_session, test_user, test_account, date(2026, 11, 2), 30, purchased=date(2026, 10, 31))
    october = _daily(client, date(2026, 10, 1), date(2026, 10, 31), by_purchase_date=True)
    november = _daily(client, date(2026, 11, 1), date(2026, 11, 30), by_purchase_date=True)
    assert october["2026-10-31"] == 30
    assert sum(november.values()) == 0


def test_daily_range_end_includes_rows_posted_after_end(client, db_session, test_user, test_account):
    # Bought on the range's last day, posted 3 days later (outside [start, end]).
    _spend(db_session, test_user, test_account, date(2026, 11, 3), 12, purchased=date(2026, 10, 31))
    assert _daily(client, date(2026, 10, 25), date(2026, 10, 31), by_purchase_date=True)["2026-10-31"] == 12


def test_daily_excludes_purchase_before_start_posted_inside(client, db_session, test_user, test_account):
    _spend(db_session, test_user, test_account, date(2026, 11, 2), 12, purchased=date(2026, 10, 31))
    assert sum(_daily(client, date(2026, 11, 1), date(2026, 11, 7), by_purchase_date=True).values()) == 0


def test_purchase_after_posting_falls_back(client, db_session, test_user, test_account):
    _spend(db_session, test_user, test_account, date(2026, 11, 2), 30, purchased=date(2026, 11, 6))
    out = _daily(client, date(2026, 11, 1), date(2026, 11, 8), by_purchase_date=True)
    assert out["2026-11-02"] == 30
    assert out["2026-11-06"] == 0


def test_patterns_saturday_counted_by_purchase_date(client, db_session, test_user, test_account):
    # 25 distinct spend days; one big charge bought Saturday 2026-10-31 posted Monday 2026-11-02.
    for i in range(24):
        _spend(db_session, test_user, test_account, date(2026, 9, 1) + timedelta(days=i), i + 1, desc=f"B{i}")
    _spend(db_session, test_user, test_account, date(2026, 11, 2), 500, purchased=date(2026, 10, 31))
    out = client.get("/spending/daily-patterns").json()
    assert out["enough_history"] is True
    by_wd = {w["weekday"]: w for w in out["weekdays"]}
    assert by_wd[6]["big_days"] == 1  # Saturday
    assert by_wd[1]["big_days"] == 0  # not Monday
    assert Decimal(out["top_days"][0]["total"]) == 500
    assert out["top_days"][0]["date"] == "2026-10-31"


# ── /transactions flag ───────────────────────────────────────────────────────

def test_transactions_by_purchase_date_flag(client, db_session, test_user, test_account):
    _spend(db_session, test_user, test_account, date(2026, 11, 2), 30, purchased=date(2026, 10, 31), desc="Late")
    _spend(db_session, test_user, test_account, date(2026, 10, 20), 9, desc="Plain")
    params = {"start": "2026-10-01", "end": "2026-10-31"}
    default = client.get("/spending/transactions", params=params).json()
    assert [i["description"] for i in default] == ["Plain"]
    flagged = client.get("/spending/transactions", params={**params, "by_purchase_date": "true"}).json()
    assert {i["description"]: i["date"] for i in flagged} == {"Late": "2026-10-31", "Plain": "2026-10-20"}
    nov = client.get("/spending/transactions", params={"start": "2026-11-01", "end": "2026-11-30",
                                                        "by_purchase_date": "true"}).json()
    assert nov == []
    nov_default = client.get("/spending/transactions", params={"start": "2026-11-01", "end": "2026-11-30"}).json()
    assert [i["description"] for i in nov_default] == ["Late"]
    assert nov_default[0]["date"] == "2026-11-02"


# ── parity ───────────────────────────────────────────────────────────────────

def test_monthly_still_posting_date(client, db_session, test_user, test_account):
    _spend(db_session, test_user, test_account, date(2026, 11, 2), 30, purchased=date(2026, 10, 31))
    r = client.get("/spending/monthly", params={"start": "2026-10-01", "end": "2026-11-30"})
    months = {e["month"]: Decimal(e["total"]) for e in r.json()}
    assert months == {"2026-11": 30}
