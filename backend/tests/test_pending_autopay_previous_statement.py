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


# --- v24 fix wave: which statement does the pending debit pay? -------------


def _build(db, monkeypatch, *, today, balance_due, next_payment, current_balance, credit_date=None,
           credit=Decimal("1200.00"), pending=(Decimal("1200.00"),), posted_debit_date=None,
           statement_day=28, due_day=25, name="Chase Sapphire", desc=AUTOPAY):
    _freeze_today(monkeypatch, today)
    user = models.User(username="prevstmt2", hashed_password="x", display_name="D")
    db.add(user)
    db.flush()
    account = models.Account(user_id=user.id, name="Checking", type=models.AccountType.checking,
                             current_balance=Decimal("10000.00"))
    db.add(account)
    db.flush()
    card = models.CreditCard(
        user_id=user.id, name=name, credit_limit=Decimal("10000.00"), statement_day=statement_day,
        due_day=due_day, is_active=True, balance_due=balance_due, current_balance=current_balance,
        next_payment_date=next_payment)
    db.add(card)
    db.flush()
    if credit_date is not None:
        db.add(models.CreditCardTransaction(card_id=card.id, user_id=user.id, date=credit_date,
                                            amount=-Decimal(credit), merchant=CARD_SIDE))
    if posted_debit_date is not None:
        db.add(models.Transaction(user_id=user.id, account_id=account.id, date=posted_debit_date,
                                  amount=-Decimal(credit), description=desc, is_actual=True))
    connection = models.BankConnection(user_id=user.id, provider="plaid", access_url_encrypted="tok",
                                       plaid_item_id="item-2")
    db.add(connection)
    db.flush()
    db.add(models.BankConnectionAccountLink(
        connection_id=connection.id, simplefin_account_id="p-chk", simplefin_account_name="Checking",
        local_account_id=account.id, is_active=True))
    for i, amount in enumerate(pending):
        db.add(models.AccountPendingTransaction(
            user_id=user.id, account_id=account.id, external_id=f"plaid:q{i}", date=today,
            amount=-Decimal(amount), description=desc, synced_at=datetime.combine(today, datetime.min.time())))
    db.commit()
    return user, account


def _walk(db, user, account, today):
    return build_forecast(db, user.id, account.id, today, today + timedelta(days=60),
                          include_unbilled_card_bills=True)


def _cc(days, prefix):
    return [(d.date, t.amount) for d in days for t in d.transactions if t.name.startswith(prefix)]


def test_old_statement_still_on_record_after_close_still_nets(db_session, monkeypatch):
    # Statement due Mar 25 is still on record after the Mar 28 close; its autopay credit
    # (Mar 25) and pending debit both belong to it. Nothing may be re-planned on top of the
    # Pending line.
    today = date(2026, 3, 29)
    user, account = _build(db_session, monkeypatch, today=today, balance_due=Decimal("1200.00"),
                           next_payment=date(2026, 3, 25), current_balance=Decimal("3000.00"),
                           credit_date=date(2026, 3, 25))
    days = _walk(db_session, user, account, today)
    assert _cc(days, "Pending") == [(today, Decimal("-1200.00"))]
    assert _cc(days, "CC Payment") == []
    assert [d.projected_balance for d in days if d.date == today] == [Decimal("8800.00")]


def test_statement_day_equals_due_day_credit_on_the_close_day_nets(db_session, monkeypatch):
    # Close and due on the 31st: the Nov statement (due Dec 31) closed Nov 30, so a credit
    # dated Dec 31 pays THAT statement and its pending debit nets.
    today = date(2026, 12, 31)
    user, account = _build(db_session, monkeypatch, today=today, balance_due=Decimal("1200.00"),
                           next_payment=date(2026, 12, 31), current_balance=Decimal("2000.00"),
                           credit_date=date(2026, 12, 31), statement_day=31, due_day=31,
                           name="Apple Card", desc="APPLECARD GSBANK PAYMENT")
    days = _walk(db_session, user, account, today)
    assert _cc(days, "Pending") == [(today, Decimal("-1200.00"))]
    assert _cc(days, "CC Payment") == []
    assert [v for d, v in _cc(days, "CC Estimate") if d == date(2027, 1, 31)] == [Decimal("-800.00")]


def test_posted_debit_pairs_with_its_credit_before_a_pending_one_can(db_session, monkeypatch):
    # A fixed payment: credit Mar 24 already has its POSTED debit. The new pending debit of
    # the same size pays the new statement and nets.
    today = date(2026, 3, 30)
    user, account = _build(db_session, monkeypatch, today=today, balance_due=NEW_STATEMENT,
                           next_payment=DUE, current_balance=NEW_STATEMENT,
                           credit_date=date(2026, 3, 24), credit=Decimal("500.00"),
                           pending=(Decimal("500.00"),), posted_debit_date=date(2026, 3, 24))
    days = _walk(db_session, user, account, today)
    assert _cc(days, "CC Payment") == [(DUE, Decimal("-2500.00"))]


def test_credit_dated_on_the_close_day_pays_the_previous_statement(db_session, monkeypatch):
    today = date(2026, 3, 28)
    user, account = _build(db_session, monkeypatch, today=today, balance_due=NEW_STATEMENT,
                           next_payment=DUE, current_balance=NEW_STATEMENT, credit_date=today)
    days = _walk(db_session, user, account, today)
    assert _cc(days, "CC Payment") == [(DUE, -NEW_STATEMENT)]


def test_statement_day_31_clamps_to_february_close(db_session, monkeypatch):
    # Feb close clamps to the 28th; a credit on the 27th pays the previous statement.
    today = date(2026, 3, 2)
    user, account = _build(db_session, monkeypatch, today=today, balance_due=NEW_STATEMENT,
                           next_payment=date(2026, 3, 25), current_balance=NEW_STATEMENT,
                           credit_date=date(2026, 2, 27), statement_day=31, due_day=25,
                           name="Apple Card", desc="APPLECARD GSBANK PAYMENT")
    days = _walk(db_session, user, account, today)
    assert _cc(days, "CC Payment") == [(date(2026, 3, 25), -NEW_STATEMENT)]


def test_statement_not_yet_entered_after_close_filters_nothing(db_session, monkeypatch):
    # balance_due 0 (nothing due yet): the pending debit is not matched to any credit and
    # takes nothing off the estimate either.
    today = date(2026, 3, 30)
    user, account = _build(db_session, monkeypatch, today=today, balance_due=Decimal("0"),
                           next_payment=None, current_balance=Decimal("3000.00"),
                           credit_date=date(2026, 3, 25))
    days = _walk(db_session, user, account, today)
    assert _cc(days, "Pending") == [(today, Decimal("-1200.00"))]
    assert all(v == Decimal("-3000.00") for d, v in _cc(days, "CC Estimate") if d == DUE)


def test_two_pending_debits_one_credit_only_one_is_the_previous_statement(db_session, monkeypatch):
    today = date(2026, 3, 30)
    user, account = _build(db_session, monkeypatch, today=today, balance_due=NEW_STATEMENT,
                           next_payment=DUE, current_balance=NEW_STATEMENT,
                           credit_date=date(2026, 3, 25), pending=(Decimal("1200.00"), Decimal("1200.00")))
    days = _walk(db_session, user, account, today)
    assert _cc(days, "CC Payment") == [(DUE, Decimal("-1800.00"))]


def test_excess_over_the_statement_comes_off_the_next_estimate_not_the_previous_debit(db_session, monkeypatch):
    # Previous statement's debit (1200, paired with the Mar 25 credit) is left out; the
    # other pending debit (1500) pays the current 1200 statement and its 300 excess comes off
    # the next estimate.
    today = date(2026, 3, 30)
    user, account = _build(db_session, monkeypatch, today=today, balance_due=Decimal("1200.00"),
                           next_payment=DUE, current_balance=Decimal("3000.00"),
                           credit_date=date(2026, 3, 25), pending=(Decimal("1200.00"), Decimal("1500.00")))
    days = _walk(db_session, user, account, today)
    assert _cc(days, "CC Payment") == []
    estimate = [v for d, v in _cc(days, "CC Estimate")]
    assert estimate and estimate[0] == -(Decimal("3000.00") - Decimal("1200.00") - Decimal("300.00"))
