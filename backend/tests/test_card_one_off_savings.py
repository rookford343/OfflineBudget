"""A one-off charged to a card never reaches a savings forecast.

`card_one_offs_by_payoff` routed an unlinked (account_id=None) card one-off to
EVERY account walk, so the card's payoff drained savings and money-market
forecasts too. Card bills are paid from checking only, the same rule the
recurring card-payment model already applies. A one-off with an explicit
account_id and funding legs keep their behavior.

All names and amounts are invented; the repo is public."""
from datetime import date
from decimal import Decimal

import pytest

from backend import models
from backend.services.forecast_engine import build_forecast

START = date(2026, 11, 26)
END = date(2027, 2, 1)
ONE_OFF = "Test Hotel Stay"


def _freeze_today(monkeypatch, fixed: date) -> None:
    """Pin date.today() in every module on the build_forecast path."""
    class _FixedDate(date):
        @classmethod
        def today(cls):
            return fixed
    monkeypatch.setattr("backend.services.forecast_engine.date", _FixedDate)
    monkeypatch.setattr("backend.services.budget_snapshot.date", _FixedDate)


@pytest.fixture(autouse=True)
def _pin_today(monkeypatch):
    _freeze_today(monkeypatch, START)


@pytest.fixture()
def savings(db_session, test_user):
    acct = models.Account(
        user_id=test_user.id, name="Test Savings",
        type=models.AccountType.savings, current_balance=Decimal("5000.00"),
    )
    db_session.add(acct)
    db_session.commit()
    return acct


def _one_off(db, user, card, **kw):
    pe = models.PlannedExpense(
        user_id=user.id, card_id=card.id, name=ONE_OFF, amount=Decimal("400.00"),
        expected_date=date(2026, 12, 5), direction=models.PlannedDirection.outflow, **kw,
    )
    db.add(pe)
    db.commit()
    return pe


def _names(entries):
    return [t.name for e in entries for t in e.transactions]


def test_card_one_off_not_in_savings_walk(db_session, test_user, test_account, savings, test_card):
    _one_off(db_session, test_user, test_card, account_id=None)
    entries = build_forecast(db_session, test_user.id, savings.id, START, END)
    assert not [n for n in _names(entries) if ONE_OFF in n]
    assert {e.projected_balance for e in entries} == {Decimal("5000.00")}


def test_card_one_off_still_in_checking_walk(db_session, test_user, test_account, savings, test_card):
    _one_off(db_session, test_user, test_card, account_id=None)
    entries = build_forecast(db_session, test_user.id, test_account.id, START, END)
    hits = [(e.date, t) for e in entries for t in e.transactions
            if t.name == f"{ONE_OFF} (via {test_card.name})"]
    assert len(hits) == 1
    # Statement day 15, due day 1: a Dec 5 charge is paid on Jan 1.
    assert hits[0][0] == date(2027, 1, 1)
    assert hits[0][1].amount == Decimal("-400.00")


def test_funded_one_off_still_leaves_savings(db_session, test_user, test_account, savings):
    pe = models.PlannedExpense(
        user_id=test_user.id, account_id=test_account.id, name=ONE_OFF,
        amount=Decimal("400.00"), expected_date=date(2026, 12, 5),
        direction=models.PlannedDirection.outflow, funding_account_id=savings.id,
    )
    db_session.add(pe)
    db_session.commit()
    entries = build_forecast(db_session, test_user.id, savings.id, START, END)
    withdrawals = [(e.date, t.amount) for e in entries for t in e.transactions
                   if t.name == f"Funding {ONE_OFF}"]
    assert withdrawals == [(date(2026, 12, 5), Decimal("-400.00"))]
