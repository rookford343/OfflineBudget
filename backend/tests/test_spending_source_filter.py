"""The Spending page source dropdown (All / a checking account / a card)
isolates the chosen source: picking a card returns only that card's rows and
picking a checking account returns only that account's rows. Before the fix,
account_id narrowed only the checking side and card_id only the card side, so
either choice still returned every row from the other side."""
from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import models
from backend.dependencies import get_db, get_current_user
from backend.routers import spending as spending_router_module
from backend.services.real_spend import classified_rows

START, END = date(2026, 8, 1), date(2026, 8, 31)


@pytest.fixture()
def seeded(db_session, test_user, test_account, test_card):
    db_session.add_all([
        models.Transaction(user_id=test_user.id, account_id=test_account.id, date=date(2026, 8, 5),
                           amount=Decimal("-40.00"), description="Kroger"),
        models.CreditCardTransaction(user_id=test_user.id, card_id=test_card.id, date=date(2026, 8, 6),
                                     amount=Decimal("25.00"), merchant="Amazon"),
    ])
    db_session.commit()
    return test_user, test_account, test_card


def _sources(rows):
    return sorted(r.source for r in rows)


def test_no_filter_returns_both_sides(db_session, seeded):
    user, _, _ = seeded
    assert _sources(classified_rows(db_session, user.id, START, END)) == ["card", "checking"]


def test_card_filter_returns_only_that_card(db_session, seeded):
    user, _, card = seeded
    assert _sources(classified_rows(db_session, user.id, START, END, card_id=card.id)) == ["card"]


def test_account_filter_returns_only_that_account(db_session, seeded):
    user, account, _ = seeded
    assert _sources(classified_rows(db_session, user.id, START, END, account_id=account.id)) == ["checking"]


def test_include_flags_still_turn_a_side_off(db_session, seeded):
    user, account, card = seeded
    assert classified_rows(db_session, user.id, START, END, account_id=account.id, include_checking=False) == []
    assert classified_rows(db_session, user.id, START, END, card_id=card.id, include_cards=False) == []


def test_both_filters_keep_both_sides(db_session, seeded):
    user, account, card = seeded
    rows = classified_rows(db_session, user.id, START, END, account_id=account.id, card_id=card.id)
    assert _sources(rows) == ["card", "checking"]


@pytest.fixture()
def client(db_session, test_user):
    app = FastAPI()
    app.include_router(spending_router_module.router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: test_user
    return TestClient(app)


def test_monthly_endpoint_card_filter_zeroes_checking(client, seeded):
    _, account, card = seeded
    params = {"start": START.isoformat(), "end": END.isoformat()}
    [by_card] = client.get("/spending/monthly", params={**params, "card_id": card.id}).json()
    assert Decimal(by_card["checking"]) == 0
    assert Decimal(by_card["cards"]) == Decimal("25.00")
    [by_acct] = client.get("/spending/monthly", params={**params, "account_id": account.id}).json()
    assert Decimal(by_acct["cards"]) == 0
    assert Decimal(by_acct["checking"]) == Decimal("40.00")
