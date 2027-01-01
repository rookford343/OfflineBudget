"""Planned transfers are verified after every bank sync path, not only the
7am full sync. Before, a real transfer that posted in a Plaid-only sync stayed
beside its scheduled plan in the forecast until the next morning. All figures
here are synthetic."""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from backend import models
from backend.services import planned_auto_settle
from backend.services.bank_sync_service import sync_all
from backend.services.forecast_engine import build_forecast


def _seed(db, username="verifier"):
    user = models.User(username=username, hashed_password="x", display_name="V")
    db.add(user)
    db.flush()
    checking = models.Account(user_id=user.id, name="Checking", type=models.AccountType.checking,
                              current_balance=Decimal("1000.00"))
    savings = models.Account(user_id=user.id, name="Savings", type=models.AccountType.savings)
    db.add_all([checking, savings])
    db.flush()
    transfer = models.PlannedTransfer(
        user_id=user.id, from_account_id=savings.id, to_account_id=checking.id,
        amount=Decimal("500.00"), target_date=date(2027, 1, 1),
        status=models.PlannedTransferStatus.scheduled,
    )
    txn = models.Transaction(
        user_id=user.id, account_id=checking.id, date=date(2026, 12, 31),
        amount=Decimal("500.00"), description="Online Transfer from SAV",
        is_actual=True, source=models.TransactionSource.bank_sync,
    )
    db.add_all([transfer, txn])
    db.commit()
    return user, checking, transfer, txn


def test_settle_after_sync_verifies_scheduled_transfer(db_session):
    user, _, transfer, txn = _seed(db_session)
    planned_auto_settle.settle_after_sync(db_session, [user.id])
    db_session.refresh(transfer)
    assert transfer.status == models.PlannedTransferStatus.verified
    assert transfer.verified_transaction_id == txn.id


def test_plaid_only_sync_path_verifies_transfers(db_session):
    user, _, transfer, txn = _seed(db_session)
    connection = models.BankConnection(user_id=user.id, access_url_encrypted="x", provider="plaid")
    db_session.add(connection)
    db_session.commit()
    with patch("backend.services.bank_sync_service.sync_connection"):
        sync_all(db_session, providers={"plaid"})
    db_session.refresh(transfer)
    assert transfer.status == models.PlannedTransferStatus.verified
    assert transfer.verified_transaction_id == txn.id


def test_verification_failure_does_not_break_auto_settle(db_session):
    user, _, transfer, txn = _seed(db_session, "good")
    from backend.services.transfer_verification import verify_scheduled_transfers as real_verify
    real = planned_auto_settle.auto_settle_planned_expenses
    settled_for = []

    def record(db, user_id):
        settled_for.append(user_id)
        return real(db, user_id)

    def flaky(db, user_id):
        if user_id == 999:
            raise RuntimeError("boom")
        return real_verify(db, user_id)

    with patch("backend.services.transfer_verification.verify_scheduled_transfers", side_effect=flaky), \
         patch.object(planned_auto_settle, "auto_settle_planned_expenses", side_effect=record):
        planned_auto_settle.settle_after_sync(db_session, [999, user.id])
    assert settled_for == sorted([999, user.id]), "auto-settle still ran for the failing user and the next"
    db_session.refresh(transfer)
    assert transfer.status == models.PlannedTransferStatus.verified


def test_verified_transfer_leaves_the_forecast(db_session):
    user, checking, transfer, _ = _seed(db_session)

    def names():
        f = build_forecast(db_session, user.id, checking.id, date(2026, 12, 31), date(2027, 1, 15))
        return [t.name for d in f for t in d.transactions] if isinstance(f, list) else str(f)

    assert "Planned Transfer from Savings" in str(names())
    planned_auto_settle.settle_after_sync(db_session, [user.id])
    assert "Planned Transfer from Savings" not in str(names())


def test_csv_import_verifies_scheduled_transfer(db_session):
    from backend import schemas
    from backend.services.import_service import run_import
    user, checking, transfer, txn = _seed(db_session, "importer")
    db_session.delete(txn)  # the real transfer arrives via the file, not a sync
    db_session.commit()
    rows = [schemas.ImportConfirmRow(date=date(2026, 12, 31), description="Online Transfer from SAV",
                                     amount=Decimal("500.00"))]
    run_import(db_session, user, rows, account_id=checking.id, card_id=None)
    db_session.refresh(transfer)
    assert transfer.status == models.PlannedTransferStatus.verified
    assert transfer.verified_transaction_id is not None
