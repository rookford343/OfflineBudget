"""A pending card-payment debit that pays the PREVIOUS statement must not reduce
the current statement's locked payoff.

Live case: the card's autopay for the old statement posted on the CARD as a
payment credit a few days before the new statement closed, while the matching
checking debit was still pending at the bank. The user then entered the new
statement by hand. The model netted the pending debit against that new
statement, so the forecast read high by the full payment (the debit also comes
off checking today, correctly, as a "Pending" line).

All figures are invented; the repo is public."""
from datetime import date, datetime, timedelta
from decimal import Decimal

from backend import models
from backend.services.forecast_engine import build_forecast

TODAY = date(2026, 3, 30)        # statement closed Mar 28, due Apr 25
DUE = date(2026, 4, 25)
OLD_PAYMENT = Decimal("1200.00")
NEW_STATEMENT = Decimal("3000.00")
AUTOPAY = "CHASE CREDIT CRD AUTOPAY 1234"
CARD_SIDE = "ONLINE PAYMENT - THANK YOU"


def _freeze_today(monkeypatch, fixed: date) -> None:
    class _FixedDate(date):
        @classmethod
        def today(cls):
            return fixed
    monkeypatch.setattr("backend.services.forecast_engine.date", _FixedDate)
    monkeypatch.setattr("backend.services.budget_snapshot.date", _FixedDate)


def _setup(db, monkeypatch, *, credit_date=date(2026, 3, 25), credit=OLD_PAYMENT, debit=OLD_PAYMENT):
    _freeze_today(monkeypatch, TODAY)
    user = models.User(username="prevstmt", hashed_password="x", display_name="D")
    db.add(user)
    db.flush()
    account = models.Account(user_id=user.id, name="Checking", type=models.AccountType.checking,
                             current_balance=Decimal("10000.00"))
    db.add(account)
    db.flush()
    card = models.CreditCard(
        user_id=user.id, name="Chase Sapphire", credit_limit=Decimal("10000.00"), statement_day=28,
        due_day=25, is_active=True, balance_due=NEW_STATEMENT, current_balance=NEW_STATEMENT,
        next_payment_date=DUE)
    db.add(card)
    db.flush()
    if credit is not None:
        db.add(models.CreditCardTransaction(card_id=card.id, user_id=user.id, date=credit_date,
                                            amount=-Decimal(credit), merchant=CARD_SIDE))
    connection = models.BankConnection(user_id=user.id, provider="plaid", access_url_encrypted="tok",
                                       plaid_item_id="item-1")
    db.add(connection)
    db.flush()
    db.add(models.BankConnectionAccountLink(
        connection_id=connection.id, simplefin_account_id="p-chk", simplefin_account_name="Checking",
        local_account_id=account.id, is_active=True))
    db.add(models.AccountPendingTransaction(
        user_id=user.id, account_id=account.id, external_id="plaid:p1", date=TODAY,
        amount=-Decimal(debit), description=AUTOPAY, synced_at=datetime(2026, 3, 30)))
    db.commit()
    return user, account


def _days(db, user, account):
    return build_forecast(db, user.id, account.id, TODAY, TODAY + timedelta(days=40),
                          include_unbilled_card_bills=True)


def _payoff_on_due(days):
    return [t.amount for d in days if d.date == DUE for t in d.transactions
            if t.is_cc_payment and t.basis and t.basis.get("kind") == "locked"]


def _pending_lines(days):
    return [t.amount for d in days for t in d.transactions if t.name.startswith("Pending")]


def test_pending_debit_for_previous_statement_does_not_reduce_the_new_one(db_session, monkeypatch):
    user, account = _setup(db_session, monkeypatch)
    days = _days(db_session, user, account)
    assert _payoff_on_due(days) == [-NEW_STATEMENT]
    # the pending debit still comes off checking today, once
    assert _pending_lines(days) == [-OLD_PAYMENT]
    # walk low reflects both: the pending debit and the full new statement
    assert min(d.projected_balance for d in days) == Decimal("10000.00") - OLD_PAYMENT - NEW_STATEMENT


def test_pending_debit_with_no_prior_card_credit_still_nets(db_session, monkeypatch):
    user, account = _setup(db_session, monkeypatch, credit=None)
    days = _days(db_session, user, account)
    assert _payoff_on_due(days) == [-(NEW_STATEMENT - OLD_PAYMENT)]
    assert _pending_lines(days) == [-OLD_PAYMENT]


def test_credit_after_the_current_close_still_nets(db_session, monkeypatch):
    # the credit posted after the statement closed: it pays THIS statement
    user, account = _setup(db_session, monkeypatch, credit_date=date(2026, 3, 29))
    days = _days(db_session, user, account)
    assert _payoff_on_due(days) == [-(NEW_STATEMENT - OLD_PAYMENT)]


def test_credit_amount_mismatch_beyond_slop_still_nets(db_session, monkeypatch):
    user, account = _setup(db_session, monkeypatch, credit=OLD_PAYMENT + Decimal("5.00"))
    days = _days(db_session, user, account)
    assert _payoff_on_due(days) == [-(NEW_STATEMENT - OLD_PAYMENT)]
