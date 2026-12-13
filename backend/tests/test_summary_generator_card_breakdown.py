import pytest
from datetime import date, datetime, timedelta
from decimal import Decimal
from backend import models
import backend.services.summary_generator as summary_generator_module
from backend.services.summary_generator import generate_daily_summary


def _user_with_checking(db, username="carduser"):
    """A checking account is needed for the snapshot to compute at all --
    generate_daily_summary only builds one when a checking account exists,
    and the card figures are read off that snapshot."""
    user = models.User(username=username, hashed_password="x", display_name="Card")
    db.add(user)
    db.flush()
    account = models.Account(
        user_id=user.id, name="Checking", type=models.AccountType.checking,
        current_balance=Decimal("1000.00"),
    )
    db.add(account)
    db.flush()
    return user, account


def test_card_row_breaks_out_balance_upcoming_payoff_and_cycle_spend(db_session):
    """the user's real Chase figures: a $8,413.20 balance is two different things
    stacked -- $6,324.50 of already-statemented debt that gets paid on the
    due date, and $2,088.70 of new spend since that statement closed. The
    email showed only the blended total, which says nothing actionable."""
    user, account = _user_with_checking(db_session)
    db_session.add(models.CreditCard(
        user_id=user.id, name="Chase Sapphire", credit_limit=Decimal("27500.00"),
        statement_day=28, due_day=25,
        current_balance=Decimal("8413.20"), balance_due=Decimal("6324.50"),
        pending_charges=Decimal("0"),
    ))
    db_session.commit()

    html, text = generate_daily_summary(db_session, user)

    for body in (html, text):
        assert "$8,413.20" in body, "current balance"
        assert "$6,324.50" in body, "upcoming payoff (balance_due)"
        assert "$2,088.70" in body, "spend so far this cycle"


def test_cycle_spend_includes_pending_charges(db_session):
    """pending_charges is spend that has happened but not posted -- it belongs
    in "spent this cycle", and budget_snapshot's Left to Spend subtracts it
    too."""
    user, account = _user_with_checking(db_session)
    db_session.add(models.CreditCard(
        user_id=user.id, name="Visa", credit_limit=Decimal("10000.00"),
        statement_day=28, due_day=25,
        current_balance=Decimal("1000.00"), balance_due=Decimal("400.00"),
        pending_charges=Decimal("50.00"), pending_charges_updated_at=datetime.utcnow(),
    ))
    db_session.commit()

    html, _ = generate_daily_summary(db_session, user)

    # 1000.00 - 400.00 + 50.00
    assert "$650.00" in html


def test_cycle_spend_going_negative_shows_zero_and_flags_stale_statement(db_session):
    """the user's real Apple Card: $47.40 balance against a $143.20 balance_due
    whose next_payment_date still said May -- balance_due is manual-entry
    only, so it goes stale after a payment and drives the subtraction
    negative. A negative "spent this cycle" is really a staleness signal,
    so say that rather than rendering a number that reads like a bug."""
    user, account = _user_with_checking(db_session)
    db_session.add(models.CreditCard(
        user_id=user.id, name="Apple Card", credit_limit=Decimal("5000.00"),
        statement_day=31, due_day=25,
        current_balance=Decimal("47.40"), balance_due=Decimal("143.20"),
        pending_charges=Decimal("0"),
    ))
    db_session.commit()

    html, text = generate_daily_summary(db_session, user)

    for body in (html, text):
        assert "-$95.80" not in body and "−$95.80" not in body, "never render the negative"
        assert "stale" in body.lower(), "flag the stale statement figure"


def _with_today(monkeypatch, fixed_today: date):
    """Pins summary_generator's `today = date.today()` to a fixed date, the
    same pattern test_email_scheduling.py uses for main.py."""
    class _FakeDate(date):
        @classmethod
        def today(cls):
            return fixed_today
    monkeypatch.setattr(summary_generator_module, "date", _FakeDate)


@pytest.mark.parametrize("today,due_day,shown,not_shown", [
    # due_day 31 on Sep 30 clamps to Sep 30, so "due in Nd" must read "due
    # today" -- not the old modulo math's "due in 1d", which disagreed with
    # the "due Sep 30" shown right next to it.
    pytest.param(date(2026, 9, 30), 31, ["due today", "due Sep 30"], ["due in 1d"], id="short_month_clamp"),
    pytest.param(date(2026, 9, 20), 25, ["due in 5d", "due Sep 25"], [], id="ordinary_case"),
])
def test_due_in_days_matches_due_date(db_session, monkeypatch, today, due_day, shown, not_shown):
    _with_today(monkeypatch, today)
    user, account = _user_with_checking(db_session, username="dueuser")
    db_session.add(models.CreditCard(
        user_id=user.id, name="Card", credit_limit=Decimal("8000.00"),
        statement_day=28, due_day=due_day,
        current_balance=Decimal("500.00"), balance_due=Decimal("500.00"),
        pending_charges=Decimal("0"),
    ))
    db_session.commit()

    html, _ = generate_daily_summary(db_session, user)

    for text in shown:
        assert text in html
    for text in not_shown:
        assert text not in html



def _upcoming_bill(db, user, account, name, *, card=None, days_ahead=2):
    due = date.today() + timedelta(days=days_ahead)
    db.add(models.RecurringItem(
        user_id=user.id, account_id=account.id, card_id=card.id if card else None, name=name,
        amount=Decimal("15.00"), type=models.RecurringType.expense,
        frequency=models.RecurringFrequency.monthly, day_of_month=due.day,
        start_date=date(2026, 1, 1),
    ))
    db.commit()


def test_upcoming_bill_name_is_html_escaped(db_session):
    """A bill's name is user text; it must not reach the email as markup."""
    user, account = _user_with_checking(db_session, "escuser")
    _upcoming_bill(db_session, user, account, "<script>alert(1)</script>")

    html, _ = generate_daily_summary(db_session, user)

    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_early_charged_bill_amount_is_muted_not_red(db_session):
    """A bill whose charge already showed up on its card is not money still to
    leave: its amount renders muted (like the dashboard), an ordinary bill red."""
    user, account = _user_with_checking(db_session, "muteuser")
    card = models.CreditCard(
        user_id=user.id, name="Visa", credit_limit=Decimal("10000.00"), statement_day=28, due_day=25,
        current_balance=Decimal("0.00"), balance_due=Decimal("0.00"),
    )
    db_session.add(card)
    db_session.flush()
    _upcoming_bill(db_session, user, account, "Acme Stream", card=card)
    _upcoming_bill(db_session, user, account, "Plain Power", days_ahead=3)
    db_session.add(models.CardPendingTransaction(
        user_id=user.id, card_id=card.id, external_id="p1", date=date.today() - timedelta(days=1),
        amount=Decimal("15.00"), merchant="ACME STREAM", synced_at=datetime.utcnow(),
    ))
    db_session.commit()

    html, _ = generate_daily_summary(db_session, user)

    acme = html[html.index("Acme Stream"):html.index("Plain Power")]
    assert "color:#64748b'>−$15.00" in acme and "charged" in acme
    assert "color:#dc2626'>−$15.00" in html[html.index("Plain Power"):]
