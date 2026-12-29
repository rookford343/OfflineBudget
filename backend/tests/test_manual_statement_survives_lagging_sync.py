"""A statement the user entered by hand survives a sync that still reports the
PREVIOUS statement.

Live case: a day after a card's statement closed, Plaid liabilities still
reported last month's statement. The user had already typed the new statement
on the card page. The sync's "same statement" branch recomputed the OLD
statement (total minus the autopay that already paid it = 0) and wrote
balance_due = 0, erasing the entry. The rule: when a statement close is newer
than the issue date the provider reports, the provider is lagging; a
balance_due entered on/after that close is left alone. Once the provider
reports the newer statement it takes over as before.

All figures are invented; the repo is public."""
from datetime import date, datetime
from decimal import Decimal

import pytest

from backend.services.plaid_client import PlaidCardStatement
from backend.services.plaid_sync_service import sync_plaid_connection
from backend.services.statement_reconcile import reconcile_statement_payment, statement_stale_reason
from backend.tests.test_plaid_sync_service import _client, _credit, _make_plaid_connection, _page, _patched

TODAY = date(2026, 4, 29)            # statement closed Apr 28 (statement_day 28)
OLD_ISSUE = date(2026, 3, 28)
NEW_ISSUE = date(2026, 4, 28)
OLD_TOTAL = Decimal("1500.00")
NEW_TOTAL = Decimal("2000.00")
NEW_DUE = date(2026, 5, 25)
OLD_DUE = date(2026, 4, 25)


@pytest.fixture(autouse=True)
def _pin_today(monkeypatch):
    class _Fixed(date):
        @classmethod
        def today(cls):
            return TODAY
    monkeypatch.setattr("backend.services.plaid_sync_service.date", _Fixed)


def _stmt(issue, balance, due):
    return PlaidCardStatement(account_id="p-card", last_statement_balance=Decimal(balance),
                              last_statement_issue_date=issue, next_payment_due_date=due,
                              minimum_payment_amount=Decimal("35.00"))


def _world(db, *, balance_due=NEW_TOTAL, entered_at=datetime(2026, 4, 29, 9, 0), next_payment=NEW_DUE):
    user, _chk, _sav, card, conn = _make_plaid_connection(db)
    card.statement_day = 28
    card.due_day = 25
    card.last_statement_issue_date = OLD_ISSUE
    card.balance_due = balance_due
    card.balance_due_updated_at = entered_at
    card.next_payment_date = next_payment
    card.current_balance = NEW_TOTAL
    db.commit()
    # The old statement's autopay already posted on the card.
    _credit(db, card, user, date(2026, 4, 25), "-1500.00", "AUTOPAY")
    return user, card, conn


def _sync(db, conn, statements):
    with _patched(_client([_page()], statements=statements)):
        sync_plaid_connection(db, conn)


def test_hand_entered_newer_statement_survives_a_lagging_plaid_statement(db_session):
    user, card, conn = _world(db_session)
    entered_at = card.balance_due_updated_at
    _sync(db_session, conn, [_stmt(OLD_ISSUE, OLD_TOTAL, OLD_DUE)])
    db_session.refresh(card)
    assert card.balance_due == NEW_TOTAL
    assert card.balance_due_updated_at == entered_at
    assert card.next_payment_date == NEW_DUE
    assert card.last_statement_issue_date == OLD_ISSUE


def test_stale_warning_stays_off_for_the_hand_entered_statement(db_session):
    user, card, conn = _world(db_session)
    _sync(db_session, conn, [_stmt(OLD_ISSUE, OLD_TOTAL, OLD_DUE)])
    db_session.refresh(card)
    assert statement_stale_reason(card, TODAY) is None


def test_plaid_reporting_the_newer_statement_takes_over(db_session):
    user, card, conn = _world(db_session)
    _sync(db_session, conn, [_stmt(NEW_ISSUE, "2010.00", NEW_DUE)])
    db_session.refresh(card)
    assert card.balance_due == Decimal("2010.00")
    assert card.last_statement_issue_date == NEW_ISSUE
    assert card.next_payment_date == NEW_DUE


def test_no_hand_entry_still_clears_the_paid_old_statement(db_session):
    """balance_due already 0 after an auto-clear: nothing to protect, so the
    old statement recompute is unchanged (stays 0, nothing raised)."""
    user, card, conn = _world(db_session, balance_due=Decimal("0.00"), entered_at=datetime(2026, 4, 26, 9, 0),
                              next_payment=NEW_DUE)
    _sync(db_session, conn, [_stmt(OLD_ISSUE, OLD_TOTAL, OLD_DUE)])
    db_session.refresh(card)
    assert card.balance_due == Decimal("0")


def test_entry_made_before_the_close_is_not_protected(db_session):
    """balance_due last entered BEFORE the new close describes the old
    statement, so the normal paid-statement recompute still applies."""
    user, card, conn = _world(db_session, balance_due=OLD_TOTAL, entered_at=datetime(2026, 4, 10, 9, 0),
                              next_payment=OLD_DUE)
    _sync(db_session, conn, [_stmt(OLD_ISSUE, OLD_TOTAL, OLD_DUE)])
    db_session.refresh(card)
    assert card.balance_due == Decimal("0")


@pytest.mark.parametrize("next_payment", [NEW_DUE, OLD_DUE])
def test_reconcile_does_not_clear_a_newer_entry_on_the_previous_statements_payment(db_session, next_payment):
    """The SimpleFIN/bank_sync path: a payment credit for the previous
    statement (dated before the new close) must not clear the new entry,
    whether or not next_payment_date was moved to the new due date."""
    user, card, conn = _world(db_session, next_payment=next_payment)
    assert reconcile_statement_payment(db_session, card, TODAY) is False
    db_session.refresh(card)
    assert card.balance_due == NEW_TOTAL


def test_genuinely_newer_plaid_statement_issued_before_the_computed_close_takes_over(db_session):
    """Plaid issues the statement a day before the card's statement_day close
    (the 27th vs a day-28 close). It is strictly newer than the stored issue
    date, so it is NOT the lagging previous statement: Plaid takes over
    even though a hand entry exists after the computed close."""
    user, card, conn = _world(db_session)
    early_issue = date(2026, 4, 27)
    assert OLD_ISSUE < early_issue < NEW_ISSUE
    _sync(db_session, conn, [_stmt(early_issue, "2010.00", NEW_DUE)])
    db_session.refresh(card)
    assert card.last_statement_issue_date == early_issue
    assert card.balance_due == Decimal("2010.00")
    assert card.next_payment_date == NEW_DUE


def test_first_plaid_statement_lagging_keeps_hand_entry(db_session):
    """A card with no stored statement date (first Plaid statement) must get
    the same lagging protection as one with a stored date."""
    user, card, conn = _world(db_session)
    card.last_statement_issue_date = None
    db_session.commit()
    _sync(db_session, conn, [_stmt(OLD_ISSUE, "1500.00", OLD_DUE)])
    db_session.refresh(card)
    assert card.balance_due == NEW_TOTAL
