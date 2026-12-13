"""A card bill charged before its own date is counted once (v18).

A card subscription modelled on the 8th showed up as a pending card charge a
few days early. Until v18 the bill counted as charged only once its date
passed, so between the charge and the 8th it was counted twice: the real
charge was in the card's pending (inside the cycle estimate's `carried` and
Left to Spend's card spending), and the bill was still "to come" (subtracted
again by Safety Margin and Left to Spend, and added again to the Forecast
tab's cycle estimate as a subscription still to post).

All names and amounts are invented; the repo is public.
"""
from datetime import date, datetime
from decimal import Decimal

import pytest

from backend import models
from backend.services.budget_snapshot import leftover_parts
from backend.services.card_bill_early_charge import CardBill, early_charged_card_bills
from backend.services.card_payment_model import card_payments
from backend.tests.test_budget_snapshot_calendar_month import _seed, _snap, _txn

AS_OF = date(2026, 10, 3)
DUE = date(2026, 10, 8)


def _bill(db, user, checking, card, *, name="Acme Stream", amount="15.00", day=8,
          freq=models.RecurringFrequency.monthly):
    item = models.RecurringItem(
        user_id=user.id, account_id=checking.id, card_id=card.id, name=name,
        amount=Decimal(amount), type=models.RecurringType.expense,
        frequency=freq, day_of_month=day, start_date=date(2026, 1, 1),
    )
    db.add(item)
    db.flush()
    return item


def _pending(db, card, d, amount, merchant="ACME STREAM"):
    db.add(models.CardPendingTransaction(
        user_id=card.user_id, card_id=card.id, external_id=f"p-{d.isoformat()}-{amount}",
        date=d, amount=Decimal(amount), merchant=merchant, synced_at=datetime(2026, 10, 3, 7, 0),
    ))
    db.flush()


def _charged(db, user):
    return leftover_parts(db, user, AS_OF).card_bills_charged


def test_pending_charge_before_due_date_counts_the_bill_as_charged(db_session):
    user, checking, card = _seed(db_session, username="early1")
    _bill(db_session, user, checking, card)
    assert _charged(db_session, user) == Decimal("0")
    _pending(db_session, card, date(2026, 10, 2), "15.47")   # tax on top of the modelled amount
    assert _charged(db_session, user) == Decimal("15.00")


def test_posted_charge_before_due_date_counts_the_bill_as_charged(db_session):
    user, checking, card = _seed(db_session, username="early2")
    _bill(db_session, user, checking, card)
    _txn(db_session, card, date(2026, 10, 2), "15.47", merchant="ACME STREAM")
    db_session.flush()
    assert _charged(db_session, user) == Decimal("15.00")


def test_unrelated_merchant_does_not_settle_the_bill(db_session):
    user, checking, card = _seed(db_session, username="early3")
    _bill(db_session, user, checking, card)
    _pending(db_session, card, date(2026, 10, 2), "15.00", merchant="CORNER CAFE")
    assert _charged(db_session, user) == Decimal("0")


def test_amount_far_from_the_bill_does_not_settle_it(db_session):
    user, checking, card = _seed(db_session, username="early4")
    _bill(db_session, user, checking, card)
    _pending(db_session, card, date(2026, 10, 2), "45.00")
    assert _charged(db_session, user) == Decimal("0")


def test_charge_more_than_a_week_early_does_not_settle_it(db_session):
    user, checking, card = _seed(db_session, username="early5")
    _bill(db_session, user, checking, card, day=12)
    _pending(db_session, card, date(2026, 10, 2), "15.00")   # 10 days before the 12th
    assert _charged(db_session, user) == Decimal("0")


def test_charge_on_another_card_does_not_settle_it(db_session):
    user, checking, card = _seed(db_session, username="early6")
    _bill(db_session, user, checking, card)
    other = models.CreditCard(
        user_id=user.id, name="Other Card", credit_limit=Decimal("1000.00"),
        statement_day=10, due_day=5,
    )
    db_session.add(other)
    db_session.flush()
    _pending(db_session, other, date(2026, 10, 2), "15.00")
    assert _charged(db_session, user) == Decimal("0")


def test_weekly_bill_is_never_settled_early(db_session):
    user, checking, card = _seed(db_session, username="early7")
    item = _bill(db_session, user, checking, card, freq=models.RecurringFrequency.weekly)
    bills = [CardBill(item.id, card.id, item.name, DUE, Decimal("15.00"))]
    _pending(db_session, card, date(2026, 10, 2), "15.00")
    assert early_charged_card_bills(db_session, user.id, bills, AS_OF) == set()


def test_one_charge_settles_one_bill(db_session):
    user, checking, card = _seed(db_session, username="early8")
    a = _bill(db_session, user, checking, card, name="Acme Stream")
    b = _bill(db_session, user, checking, card, name="Acme Stream Plus", day=9)
    bills = [
        CardBill(a.id, card.id, a.name, DUE, Decimal("15.00")),
        CardBill(b.id, card.id, b.name, date(2026, 10, 9), Decimal("15.00")),
    ]
    _pending(db_session, card, date(2026, 10, 2), "15.00")
    assert len(early_charged_card_bills(db_session, user.id, bills, AS_OF)) == 1


def test_charge_linked_to_another_bill_does_not_settle_this_one(db_session):
    user, checking, card = _seed(db_session, username="early9")
    item = _bill(db_session, user, checking, card)
    other = _bill(db_session, user, checking, card, name="Acme Music", day=20)
    db_session.add(models.CreditCardTransaction(
        card_id=card.id, user_id=user.id, date=date(2026, 10, 2), amount=Decimal("15.00"),
        merchant="ACME STREAM", recurring_item_id=other.id,
        source=models.CardTransactionSource.bank_sync,
    ))
    db_session.flush()
    bills = [CardBill(item.id, card.id, item.name, DUE, Decimal("15.00"))]
    assert early_charged_card_bills(db_session, user.id, bills, AS_OF) == set()


def test_scenario_proposal_is_never_settled(db_session):
    user, checking, card = _seed(db_session, username="early10")
    _pending(db_session, card, date(2026, 10, 2), "15.00")
    bills = [CardBill(-1, card.id, "Acme Stream", DUE, Decimal("15.00"))]
    assert early_charged_card_bills(db_session, user.id, bills, AS_OF) == set()


def test_left_to_spend_counts_an_early_pending_bill_once(db_session):
    """Leftover holds the bill; card pending holds the real charge; the
    add-back nets the bill out, so only the real charge is left."""
    user, checking, card = _seed(db_session, username="early11")
    _bill(db_session, user, checking, card)
    _pending(db_session, card, date(2026, 10, 2), "15.47")
    card.pending_charges = Decimal("15.47")
    snap = _snap(db_session, user, checking, AS_OF)
    assert snap.left_to_spend == snap.leftover + Decimal("15.00") - Decimal("15.47")


def test_cycle_estimate_does_not_add_a_bill_already_pending(db_session):
    """Forecast tab path: the pending charge is inside `carried`, so the bill
    is not added again as a subscription still to post before the close."""
    # A statement due 11/25 and a balance above it put the card on the cycle
    # estimate (close 10/28), where the 10/8 bill is a subscription still to post.
    user, checking, card = _seed(
        db_session, username="early12", current_balance="100.00", balance_due="50.00",
    )
    _bill(db_session, user, checking, card)
    db_session.commit()

    def subs():
        payments = card_payments(
            db_session, user, checking, AS_OF, date(2026, 12, 31),
            include_unbilled_card_bills=True, today=AS_OF,
        )
        estimates = [
            p for p in payments
            if p.card_id == card.id and p.basis and p.basis.get("kind") == "cycle_estimate"
        ]
        assert estimates, "fixture no longer reaches the cycle-estimate path"
        return sum((Decimal(str(p.basis["subscriptions_before_close"])) for p in estimates), Decimal("0"))

    assert subs() == Decimal("15.00")
    _pending(db_session, card, date(2026, 10, 2), "15.47")
    db_session.commit()
    assert subs() == Decimal("0")


# --- aggregator names are not evidence on their own -------------------------

def test_aggregator_word_alone_does_not_settle_by_name(db_session):
    """"APPLE.COM/BILL" shares only "apple" with "Apple TV+": any Apple
    subscription would look the same, so name alone must not settle it."""
    user, checking, card = _seed(db_session, username="early13")
    _bill(db_session, user, checking, card, name="Apple TV+", amount="15.00")
    _pending(db_session, card, date(2026, 10, 2), "15.00", merchant="APPLE.COM/BILL")
    assert _charged(db_session, user) == Decimal("0")


def test_named_merchant_still_settles_by_name(db_session):
    user, checking, card = _seed(db_session, username="early14")
    _bill(db_session, user, checking, card, name="Acme Stream", amount="15.00")
    _pending(db_session, card, date(2026, 10, 2), "15.00", merchant="ACME STREAM")
    assert _charged(db_session, user) == Decimal("15.00")


def test_aggregator_plus_real_word_settles_by_name(db_session):
    user, checking, card = _seed(db_session, username="early15")
    _bill(db_session, user, checking, card, name="Amazon Prime", amount="15.00")
    _pending(db_session, card, date(2026, 10, 2), "15.00", merchant="AMAZON PRIME MEMBERSHIP")
    assert _charged(db_session, user) == Decimal("15.00")


def test_aggregator_charge_linked_by_the_importer_still_settles(db_session):
    user, checking, card = _seed(db_session, username="early16")
    item = _bill(db_session, user, checking, card, name="Apple TV+", amount="15.00")
    _txn(db_session, card, date(2026, 10, 2), "15.00", merchant="APPLE.COM/BILL")
    txn = db_session.query(models.CreditCardTransaction).one()
    txn.recurring_item_id = item.id
    db_session.flush()
    assert _charged(db_session, user) == Decimal("15.00")


# --- the cycle estimate matches on the same (entered) amount as Leftover ----

def test_cycle_estimate_early_match_uses_the_entered_statement_amount(db_session):
    """The bill is modelled at one amount but this month's statement amount
    was entered; Leftover's add-back matches on the entered amount, so the
    cycle estimate must too, or it adds the bill again on top of the charge."""
    user, checking, card = _seed(
        db_session, username="early17", current_balance="100.00", balance_due="50.00",
    )
    item = _bill(db_session, user, checking, card, amount="15.00")
    db_session.add(models.BillAmountOverride(
        user_id=user.id, recurring_item_id=item.id, due_date=DUE, actual_amount=Decimal("40.00"),
    ))
    _pending(db_session, card, date(2026, 10, 2), "41.00")
    db_session.commit()
    assert _charged(db_session, user) == Decimal("40.00")   # Leftover side
    payments = card_payments(
        db_session, user, checking, AS_OF, date(2026, 12, 31),
        include_unbilled_card_bills=True, today=AS_OF,
    )
    estimates = [p for p in payments if p.card_id == card.id and p.basis and p.basis.get("kind") == "cycle_estimate"]
    assert estimates, "fixture no longer reaches the cycle-estimate path"
    assert sum((Decimal(str(p.basis["subscriptions_before_close"])) for p in estimates), Decimal("0")) == Decimal("0")


# --- v19: the subscription fallback and the next cycle ------------------------

def _flat_payments(db, user, checking, card, today):
    payments = card_payments(
        db, user, checking, today, date(2026, 12, 31),
        include_unbilled_card_bills=True, today=today,
    )
    return [p for p in payments if p.card_id == card.id and p.basis and p.basis.get("kind") == "subscription_flat"]


def test_subscription_fallback_keeps_an_early_charged_bill_with_no_cycle_estimate(db_session):
    """A card with no balance, statement or manual estimate takes the
    subscription fallback and has no cycle estimate, so nothing else holds an
    early charge: the 10/8 bill keeps its 11/25 payoff once its real charge is
    pending (10/2), or the money would drop out of the checking forecast."""
    user, checking, card = _seed(db_session, username="early18")
    _bill(db_session, user, checking, card)
    db_session.commit()

    before = {p.due: p.amount for p in _flat_payments(db_session, user, checking, card, AS_OF)}
    # Not vacuous: the fallback is what produced a payoff on 11/25.
    assert before[date(2026, 11, 25)] == Decimal("15.00")

    _pending(db_session, card, date(2026, 10, 2), "15.47")
    db_session.commit()
    after = {p.due: p.amount for p in _flat_payments(db_session, user, checking, card, AS_OF)}
    assert after == before


def test_fallback_keeps_an_early_charged_bill_when_no_next_payment_date(db_session):
    """Same, for a card with a balance but no next_payment_date (still no
    cycle estimate): the early charge is not inside any other payoff."""
    user, checking, card = _seed(db_session, username="early18c", current_balance="100.00")
    card.next_payment_date = None
    _bill(db_session, user, checking, card)
    db_session.commit()

    def total():
        payments = card_payments(
            db_session, user, checking, AS_OF, date(2026, 12, 31),
            include_unbilled_card_bills=True, today=AS_OF,
        )
        assert not any(p.basis and p.basis.get("kind") == "cycle_estimate" for p in payments if p.card_id == card.id)
        return sum((p.amount for p in payments if p.card_id == card.id), Decimal("0"))

    before = total()
    assert before > 0
    _pending(db_session, card, date(2026, 10, 2), "15.00")
    db_session.commit()
    assert total() == before


@pytest.fixture
def pinned_today(monkeypatch):
    """The real forecast walk reads date.today(); pin it to AS_OF."""
    class _FixedDate(date):
        @classmethod
        def today(cls):
            return AS_OF
    monkeypatch.setattr("backend.services.forecast_engine.date", _FixedDate)


def _real_safety_margin(db, user, checking):
    from backend.services.budget_snapshot import compute_budget_snapshot
    db.commit()
    return compute_budget_snapshot(db, user, checking.id, as_of=AS_OF).safety_margin


def test_safety_margin_counts_an_early_charged_bill_once_on_a_no_estimate_card(db_session, pinned_today):
    """No cycle estimate: the early-charged bill stays in the walk, and the
    Safety Margin's own subtraction nets out, so the figure is the same as
    before the charge showed up (the bill counted exactly once)."""
    user, checking, card = _seed(db_session, username="early20")
    _bill(db_session, user, checking, card)
    before = _real_safety_margin(db_session, user, checking)
    _pending(db_session, card, date(2026, 10, 2), "15.00")
    assert _real_safety_margin(db_session, user, checking) == before


def test_safety_margin_counts_an_early_charged_bill_once_on_a_cycle_estimate_card(db_session, pinned_today):
    """Cycle estimate: the early charge is inside `carried`; the bill is not
    added again, and the figure is unchanged by the charge showing up."""
    user, checking, card = _seed(db_session, username="early21", current_balance="100.00")
    _bill(db_session, user, checking, card)
    before = _real_safety_margin(db_session, user, checking)
    _pending(db_session, card, date(2026, 10, 2), "15.00")
    assert _real_safety_margin(db_session, user, checking) == before


def test_charge_before_the_close_for_a_bill_after_it_is_not_projected_again(db_session):
    """Close 10/28. The bill is dated 10/30 (after the close) but its real
    charge is already pending on 10/26, so it sits in this cycle's carried
    balance. The next cycle's subscription projection must not add it again."""
    today = date(2026, 10, 27)
    user, checking, card = _seed(
        db_session, username="early19", current_balance="100.00", balance_due="50.00", pending="15.00",
    )
    _bill(db_session, user, checking, card, day=30)
    db_session.commit()

    def next_cycle_subs():
        payments = card_payments(
            db_session, user, checking, today, date(2026, 12, 31),
            include_unbilled_card_bills=True, today=today,
        )
        assert any(p.card_id == card.id and p.basis and p.basis.get("kind") == "cycle_estimate" for p in payments), \
            "fixture no longer reaches the cycle-estimate path"
        return sum(
            (p.amount for p in payments
             if p.card_id == card.id and p.basis and p.basis.get("kind") == "subscription_flat"
             and p.due == date(2026, 12, 25)),
            Decimal("0"),
        )

    assert next_cycle_subs() == Decimal("15.00")
    _pending(db_session, card, date(2026, 10, 26), "15.00")
    db_session.commit()
    assert next_cycle_subs() == Decimal("0")
