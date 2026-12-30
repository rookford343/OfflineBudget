"""One-off Plaid purchase-date backfill (scripts/backfill_purchase_dates.py).
All figures and ids are invented; Plaid is an httpx.MockTransport."""
import importlib.util
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from backend import models

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("backfill_purchase_dates", ROOT / "scripts" / "backfill_purchase_dates.py")
bf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bf)


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    monkeypatch.setattr("backend.services.plaid_client.settings.PLAID_CLIENT_ID", "test-client-id")
    monkeypatch.setattr("backend.services.plaid_client.settings.PLAID_SECRET", "test-invented-secret")  # noqa: S105
    monkeypatch.setattr("backend.services.plaid_client.settings.PLAID_ENV", "production")
    monkeypatch.setattr(bf, "decrypt", lambda c: c)


def _raw(tid, d, auth):
    return {"transaction_id": tid, "account_id": "p-chk", "date": d, "authorized_date": auth,
            "amount": 5.0, "name": "Shop", "original_description": None, "merchant_name": None, "pending": False}


def _setup(db, username="dan"):
    user = models.User(username=username, hashed_password="x", display_name="u")
    db.add(user)
    db.flush()
    acct = models.Account(user_id=user.id, name="Checking", type=models.AccountType.checking,
                          current_balance=Decimal("1.00"))
    card = models.CreditCard(user_id=user.id, name="Visa", credit_limit=Decimal("5000"), statement_day=5,
                             due_day=1, current_balance=Decimal("0"))
    db.add_all([acct, card])
    db.flush()
    conn = models.BankConnection(user_id=user.id, access_url_encrypted=f"tok-{username}", provider="plaid",
                                 plaid_item_id=f"item-{username}")
    db.add(conn)
    db.flush()
    db.add_all([
        models.BankConnectionAccountLink(connection_id=conn.id, simplefin_account_id="p-chk",
                                         simplefin_account_name="Checking", local_account_id=acct.id),
        models.BankConnectionAccountLink(connection_id=conn.id, simplefin_account_id="p-card",
                                         simplefin_account_name="Visa", local_credit_card_id=card.id),
    ])
    db.commit()
    return user, acct, card


def _txn(user, acct, ext, d, *, alt=None, pdate=None, notes=None):
    return models.Transaction(user_id=user.id, account_id=acct.id, date=d, amount=Decimal("-5.00"),
                              description="x", external_id=ext, alt_external_id=alt, purchase_date=pdate,
                              notes=notes)


def _card_txn(user, card, ext, d):
    return models.CreditCardTransaction(user_id=user.id, card_id=card.id, date=d, amount=Decimal("-5.00"),
                                        merchant="m", description="m", external_id=ext)


def _transport(pages, bodies=None):
    def handler(request):
        body = json.loads(request.content)
        if bodies is not None:
            bodies.append(body)
        return httpx.Response(200, json=pages[min(len(bodies or [0]) - 1, len(pages) - 1)] if bodies is not None else pages[0])
    return httpx.MockTransport(handler)


def _seed(db):
    user, acct, card = _setup(db)
    rows = {
        "a": _txn(user, acct, "plaid:t1", date(2026, 12, 2)),
        "alt": _txn(user, acct, "sf-9", date(2026, 12, 3), alt="plaid:t2"),
        "set": _txn(user, acct, "plaid:t3", date(2026, 12, 4), pdate=date(2026, 12, 1)),
        "noauth": _txn(user, acct, "plaid:t4", date(2026, 12, 5)),
        "manual": _txn(user, acct, None, date(2026, 12, 2)),
        "sf": _txn(user, acct, "sf-1", date(2026, 12, 2)),
        "edited": _txn(user, acct, "plaid:t6", date(2026, 12, 6), notes="mine"),
        "card": _card_txn(user, card, "plaid:t5", date(2026, 12, 7)),
    }
    db.add_all(rows.values())
    db.commit()
    pages = [{"transactions": [
        _raw("t1", "2026-12-02", "2026-11-30"), _raw("t2", "2026-12-03", "2026-12-01"),
        _raw("t3", "2026-12-04", "2026-12-02"), _raw("t4", "2026-12-05", None),
        _raw("t5", "2026-12-07", "2026-12-05"), _raw("t6", "2026-12-06", "2026-12-04"),
    ], "total_transactions": 6}]
    return user, rows, pages


def test_dry_run_writes_nothing(db_session):
    _, rows, pages = _seed(db_session)
    counts = bf.backfill(db_session, apply=False, transport=_transport(pages), today=date(2026, 12, 30))
    db_session.expire_all()
    assert all(r.purchase_date in (None, date(2026, 12, 1)) for r in rows.values())
    assert rows["a"].purchase_date is None and rows["card"].purchase_date is None
    assert counts["would_fill"] == 3 and counts["filled"] == 0


def test_apply_fills_only_nulls_on_plaid_rows(db_session):
    _, rows, pages = _seed(db_session)
    counts = bf.backfill(db_session, apply=True, transport=_transport(pages), today=date(2026, 12, 30))
    db_session.commit()  # backfill() only stages; main() commits
    db_session.expire_all()
    assert rows["a"].purchase_date == date(2026, 11, 30)
    assert rows["alt"].purchase_date == date(2026, 12, 1)  # matched through alt_external_id
    assert rows["card"].purchase_date == date(2026, 12, 5)
    assert rows["set"].purchase_date == date(2026, 12, 1)  # never overwritten
    assert rows["noauth"].purchase_date is None  # no authorized_date
    assert rows["manual"].purchase_date is None and rows["sf"].purchase_date is None
    assert rows["edited"].purchase_date is None  # user-edited left alone
    assert counts["filled"] == 3


def test_other_users_and_unlinked_rows_untouched(db_session):
    _, _, pages = _seed(db_session)
    other = models.User(username="eve", hashed_password="x", display_name="e")
    db_session.add(other)
    db_session.flush()
    oacct = models.Account(user_id=other.id, name="Checking", type=models.AccountType.checking,
                           current_balance=Decimal("1.00"))
    db_session.add(oacct)
    db_session.flush()
    stray = _txn(other, oacct, "plaid:t1", date(2026, 12, 2))  # another user's row, same Plaid id
    db_session.add(stray)
    db_session.commit()
    bf.backfill(db_session, apply=True, transport=_transport(pages), today=date(2026, 12, 30))
    db_session.expire_all()
    assert stray.purchase_date is None


def test_pagination_covers_total(db_session):
    user, acct, _ = _setup(db_session)
    db_session.add_all([_txn(user, acct, "plaid:t1", date(2026, 12, 2)), _txn(user, acct, "plaid:t2", date(2026, 12, 3))])
    db_session.commit()
    pages = [{"transactions": [_raw("t1", "2026-12-02", "2026-12-01")], "total_transactions": 2},
             {"transactions": [_raw("t2", "2026-12-03", "2026-12-02")], "total_transactions": 2}]
    bodies = []
    bf.backfill(db_session, apply=True, transport=_transport(pages, bodies), today=date(2026, 12, 30))
    assert [b["options"]["offset"] for b in bodies] == [0, 1]
    assert bodies[0]["start_date"] == "2026-11-22" and bodies[0]["end_date"] == "2026-12-30"
    assert all(r.purchase_date is not None for r in db_session.query(models.Transaction))


def test_plaid_error_exits_nonzero_without_partial_commit(db_session, monkeypatch, capsys):
    _, rows, pages = _seed(db_session)
    user2, acct2, _ = _setup(db_session, "zed")
    db_session.add(_txn(user2, acct2, "plaid:z1", date(2026, 12, 2)))
    db_session.commit()
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(200, json=pages[0])
        return httpx.Response(400, json={"error_code": "ITEM_LOGIN_REQUIRED", "error_message": "no"})

    monkeypatch.setattr(bf, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(bf, "_transport", httpx.MockTransport(handler), raising=False)
    code = bf.main(["--apply"])
    db_session.expire_all()
    assert code != 0
    assert rows["a"].purchase_date is None
    out = capsys.readouterr().out
    assert "tok-" not in out and "$" not in out


def test_main_defaults_to_dry_run_and_prints_counts_only(db_session, monkeypatch, capsys):
    _, rows, pages = _seed(db_session)
    monkeypatch.setattr(bf, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(bf, "_transport", _transport(pages), raising=False)
    assert bf.main([]) == 0
    db_session.expire_all()
    assert rows["a"].purchase_date is None
    out = capsys.readouterr().out
    assert "dry-run" in out and "plaid:" not in out and "t1" not in out and "tok-" not in out
