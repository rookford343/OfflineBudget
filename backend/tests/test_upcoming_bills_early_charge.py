"""Upcoming Bills lists a card bill whose real charge already arrived (v19).

The bill stays in the list (hiding it would look like a lost bill) but is
marked charged: `charged_early` / `charged_on` on the API, a "charged" label in
the daily email's HTML and text. Names and amounts are invented; the repo is
public.
"""
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from backend import models
from backend.services.upcoming_bills import upcoming_bills
from backend.tests.test_recurring_upcoming import TODAY, _client

NOW = date(2026, 8, 28)


def _setup(db, username):
    user = models.User(username=username, hashed_password="x", display_name="U")
    db.add(user)
    db.flush()
    checking = models.Account(user_id=user.id, name="Checking", type=models.AccountType.checking,
                              current_balance=Decimal("5000.00"))
    card = models.CreditCard(user_id=user.id, name="Test Visa", credit_limit=Decimal("5000.00"),
                             statement_day=28, due_day=25)
    db.add_all([checking, card])
    db.flush()
    db.add_all([
        models.RecurringItem(
            user_id=user.id, account_id=checking.id, card_id=card.id, name="Acme Stream",
            amount=Decimal("15.00"), type=models.RecurringType.expense,
            frequency=models.RecurringFrequency.monthly, day_of_month=30, start_date=date(2026, 1, 1)),
        models.RecurringItem(
            user_id=user.id, account_id=checking.id, name="Fake Power Co",
            amount=Decimal("90.00"), type=models.RecurringType.expense,
            frequency=models.RecurringFrequency.monthly, day_of_month=30, start_date=date(2026, 1, 1)),
    ])
    db.flush()
    return user, card


def _pending(db, card, d, amount="15.47"):
    db.add(models.CardPendingTransaction(
        user_id=card.user_id, card_id=card.id, external_id="p1", date=d,
        amount=Decimal(amount), merchant="ACME STREAM", synced_at=datetime(2026, 8, 28, 7, 0),
    ))
    db.commit()


def test_service_marks_the_early_charged_card_bill_and_keeps_it_listed(db_session):
    user, card = _setup(db_session, "upc1")
    db_session.commit()
    rows = {b.name: b for b in upcoming_bills(db_session, user.id, NOW, 7)}
    assert rows["Acme Stream"].charged_early is False and rows["Acme Stream"].charged_on is None

    _pending(db_session, card, date(2026, 8, 27))
    rows = {b.name: b for b in upcoming_bills(db_session, user.id, NOW, 7)}
    assert rows["Acme Stream"].charged_early is True
    assert rows["Acme Stream"].charged_on == date(2026, 8, 27)
    assert rows["Acme Stream"].amount == Decimal("15.00")          # still listed, same amount
    assert rows["Fake Power Co"].charged_early is False             # a bill with no card charge is still due


def test_endpoint_carries_the_charged_fields(db_session):
    user, card = _setup(db_session, "upc2")
    _pending(db_session, card, date(2026, 8, 27))
    client = _client(db_session, user)
    with patch(TODAY, return_value=NOW):
        body = client.get("/recurring/upcoming?days=7").json()
    by_name = {r["name"]: r for r in body}
    assert by_name["Acme Stream"]["charged_early"] is True
    assert by_name["Acme Stream"]["charged_on"] == "2026-08-27"
    assert by_name["Fake Power Co"]["charged_early"] is False
    assert by_name["Fake Power Co"]["charged_on"] is None


def test_email_labels_the_charged_bill_in_html_and_text(db_session):
    from backend.services.summary_generator import generate_daily_summary
    import backend.services.summary_generator as sg

    user, card = _setup(db_session, "upc3")
    _pending(db_session, card, date(2026, 8, 27))

    class _FixedDate(date):
        @classmethod
        def today(cls):
            return NOW
    orig = sg.date
    sg.date = _FixedDate
    try:
        html, text = generate_daily_summary(db_session, user)
    finally:
        sg.date = orig

    html_up = html[html.index("Upcoming (next 7 days)"): html.index("Credit Cards")]
    text_up = text[text.index("UPCOMING BILLS"): text.index("CREDIT CARDS")]
    assert "Acme Stream" in html_up and "charged" in html_up
    assert "Acme Stream: -$15.00 (charged)" in text_up
    # The bill with no card charge carries no label.
    power_text = next(line for line in text_up.splitlines() if "Fake Power Co" in line)
    assert "charged" not in power_text
    power_html = html_up[html_up.index("Fake Power Co"):]
    assert "charged" not in power_html.split("</tr>")[0]
