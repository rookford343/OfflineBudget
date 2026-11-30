"""An interest-earning account's month-end forecast builds without crashing.

The monthly "Interest Credit" ForecastTransaction omitted `category_name`, which
the pydantic schema requires (Optional with no default). build_forecast raised a
ValidationError on the last day of any month for an account with an interest
rate. The walk must complete and post a positive Interest Credit on month end.

All names and amounts are invented; the repo is public."""
from datetime import date
from decimal import Decimal

import pytest

from backend import models
from backend.services.forecast_engine import build_forecast

START = date(2026, 11, 26)
END = date(2026, 12, 2)
MONTH_END = date(2026, 11, 30)
INTEREST = "Interest Credit"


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
def money_market(db_session, test_user):
    acct = models.Account(
        user_id=test_user.id, name="Test Money Market",
        type=models.AccountType.money_market, current_balance=Decimal("10000.00"),
        interest_rate=Decimal("4.5000"),
    )
    db_session.add(acct)
    db_session.commit()
    return acct


def test_month_end_interest_credit_does_not_crash(db_session, test_user, money_market):
    entries = build_forecast(db_session, test_user.id, money_market.id, START, END)

    credits = [
        (e.date, t) for e in entries for t in e.transactions if t.name == INTEREST
    ]
    assert len(credits) == 1
    day, credit = credits[0]
    assert day == MONTH_END
    assert credit.amount > 0
