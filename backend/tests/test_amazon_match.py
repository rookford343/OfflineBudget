"""Amazon shipment/refund matching against card and checking charges."""
from datetime import date
from decimal import Decimal

import pytest

from backend import models
from backend.services.amazon.match import amazon_charges, is_amazon_retail, rematch

_order_seq = iter(range(1, 10_000))


@pytest.fixture()
def member(db_session, test_user):
    m = models.HouseholdMember(user_id=test_user.id, name="Pat")
    db_session.add(m)
    db_session.commit()
    return m


@pytest.fixture()
def imp(db_session, test_user, member):
    i = models.AmazonImport(user_id=test_user.id, member_id=member.id, file_kind="csv")
    db_session.add(i)
    db_session.commit()
    return i


def _card(db, user, last4="1111"):
    c = models.CreditCard(
        user_id=user.id, name=f"Card {last4}", last_four=last4,
        credit_limit=Decimal("5000"), statement_day=1, due_day=20,
    )
    db.add(c)
    db.commit()
    return c


def _charge(db, user, card, day, amount, merchant="AMZN Mktp US*2X4AB"):
    t = models.CreditCardTransaction(
        card_id=card.id, user_id=user.id, date=day, amount=Decimal(amount), merchant=merchant,
    )
    db.add(t)
    db.commit()
    return t


def _items(db, user, member, imp, ship, amounts, last4=None, order_id=None):
    order_id = order_id or f"111-{next(_order_seq):07d}-0000001"
    rows = []
    for n, amt in enumerate(amounts, 1):
        row = models.AmazonOrderItem(
            user_id=user.id, member_id=member.id, import_id=imp.id, order_id=order_id,
            line_no=n, order_date=ship, ship_date=ship, product_name="Widget", quantity=1,
            item_total=Decimal(amt), payment_last4=last4,
        )
        db.add(row)
        rows.append(row)
    db.commit()
    return rows


def test_is_amazon_retail():
    assert is_amazon_retail("AMZN Mktp US*2X4AB")
    assert is_amazon_retail("Amazon.com*1A2B3")
    for text in ("WHOLEFDS MKT 123", "Prime Video*AB", "Kindle Svcs", "Audible", None, ""):
        assert not is_amazon_retail(text)


def test_amazon_charges_filters_and_normalizes(db_session, test_user):
    card = _card(db_session, test_user)
    _charge(db_session, test_user, card, date(2026, 3, 12), "15.50")
    _charge(db_session, test_user, card, date(2026, 3, 12), "9.00", merchant="Audible")
    acct = models.Account(user_id=test_user.id, name="Chk", type=models.AccountType.checking)
    db_session.add(acct)
    db_session.commit()
    for amt, actual in (("-20.00", True), ("-30.00", False)):
        db_session.add(models.Transaction(
            user_id=test_user.id, account_id=acct.id, date=date(2026, 3, 12),
            amount=Decimal(amt), description="AMAZON.COM*ZZ", is_actual=actual,
        ))
    db_session.commit()
    out = amazon_charges(db_session, test_user.id, date(2026, 3, 1), date(2026, 3, 31))
    assert sorted((c.kind, c.amount) for c in out) == [("card", Decimal("15.50")), ("checking", Decimal("20.00"))]
    assert next(c for c in out if c.kind == "card").last4 == "1111"


def test_one_to_one_match_within_window(db_session, test_user, member, imp):
    card = _card(db_session, test_user)
    txn = _charge(db_session, test_user, card, date(2026, 3, 12), "15.50")
    rows = _items(db_session, test_user, member, imp, date(2026, 3, 10), ["10.00", "5.50"])
    stats = rematch(db_session, test_user.id)
    assert stats.matched_shipments == 1 and stats.unmatched_shipments == 0
    for r in rows:
        assert r.matched_card_txn_id == txn.id
        assert r.charge_date == date(2026, 3, 12)


@pytest.mark.parametrize("day,amount,expected", [
    (date(2026, 3, 14), "15.50", False),
    (date(2026, 3, 12), "15.52", False),
    (date(2026, 3, 12), "15.51", True),
    (date(2026, 3, 9), "15.50", True),
    (date(2026, 3, 8), "15.50", False),
])
def test_outside_window_or_amount_off_by_two_cents_unmatched(
    db_session, test_user, member, imp, day, amount, expected
):
    card = _card(db_session, test_user)
    _charge(db_session, test_user, card, day, amount)
    rows = _items(db_session, test_user, member, imp, date(2026, 3, 10), ["10.00", "5.50"])
    rematch(db_session, test_user.id)
    assert (rows[0].matched_card_txn_id is not None) is expected


def test_prefers_last4(db_session, test_user, member, imp):
    c1, c2 = _card(db_session, test_user, "1111"), _card(db_session, test_user, "2222")
    _charge(db_session, test_user, c1, date(2026, 3, 11), "12.00")
    t2 = _charge(db_session, test_user, c2, date(2026, 3, 11), "12.00")
    rows = _items(db_session, test_user, member, imp, date(2026, 3, 10), ["12.00"], last4="2222")
    rematch(db_session, test_user.id)
    assert rows[0].matched_card_txn_id == t2.id


def test_each_charge_used_once(db_session, test_user, member, imp):
    card = _card(db_session, test_user)
    _charge(db_session, test_user, card, date(2026, 3, 11), "12.00")
    a = _items(db_session, test_user, member, imp, date(2026, 3, 10), ["12.00"])
    b = _items(db_session, test_user, member, imp, date(2026, 3, 10), ["12.00"])
    stats = rematch(db_session, test_user.id)
    assert stats.matched_shipments == 1 and stats.unmatched_shipments == 1
    assert sum(r[0].matched_card_txn_id is not None for r in (a, b)) == 1


def test_subset_fallback_two_shipments_one_charge(db_session, test_user, member, imp):
    card = _card(db_session, test_user)
    txn = _charge(db_session, test_user, card, date(2026, 3, 11), "27.25")
    a = _items(db_session, test_user, member, imp, date(2026, 3, 10), ["20.00"])
    b = _items(db_session, test_user, member, imp, date(2026, 3, 10), ["7.25"])
    stats = rematch(db_session, test_user.id)
    assert stats.matched_shipments == 2
    assert a[0].matched_card_txn_id == b[0].matched_card_txn_id == txn.id


def test_gift_card_shipment_stays_unmatched_without_stealing(db_session, test_user, member, imp):
    card = _card(db_session, test_user)
    _charge(db_session, test_user, card, date(2026, 3, 11), "30.00")
    _charge(db_session, test_user, card, date(2026, 3, 11), "7.00")
    a = _items(db_session, test_user, member, imp, date(2026, 3, 10), ["30.00"])
    b = _items(db_session, test_user, member, imp, date(2026, 3, 10), ["30.00"], last4=None)
    rematch(db_session, test_user.id)
    assert a[0].matched_card_txn_id is not None
    assert b[0].matched_card_txn_id is None


def test_checking_match_and_rematch_clears(db_session, test_user, member, imp):
    acct = models.Account(user_id=test_user.id, name="Chk", type=models.AccountType.checking)
    db_session.add(acct)
    db_session.commit()
    t = models.Transaction(
        user_id=test_user.id, account_id=acct.id, date=date(2026, 3, 11),
        amount=Decimal("-12.00"), description="Amazon.com*1A2B3", is_actual=True,
    )
    db_session.add(t)
    db_session.commit()
    rows = _items(db_session, test_user, member, imp, date(2026, 3, 10), ["12.00"])
    rematch(db_session, test_user.id)
    assert rows[0].matched_txn_id == t.id and rows[0].matched_card_txn_id is None
    t.amount = Decimal("-99.00")
    db_session.commit()
    rematch(db_session, test_user.id)
    assert rows[0].matched_txn_id is None and rows[0].charge_date is None


def test_member_scoped_rematch_keeps_other_members_claims(db_session, test_user, member, imp):
    other = models.HouseholdMember(user_id=test_user.id, name="Sam")
    db_session.add(other)
    db_session.commit()
    imp2 = models.AmazonImport(user_id=test_user.id, member_id=other.id, file_kind="csv")
    db_session.add(imp2)
    db_session.commit()
    card = _card(db_session, test_user)
    _charge(db_session, test_user, card, date(2026, 3, 11), "12.00")
    a = _items(db_session, test_user, member, imp, date(2026, 3, 10), ["12.00"])
    b = _items(db_session, test_user, other, imp2, date(2026, 3, 10), ["12.00"])
    rematch(db_session, test_user.id)
    winner, loser = (a, b) if a[0].matched_card_txn_id else (b, a)
    rematch(db_session, test_user.id, member_id=loser[0].member_id)
    assert winner[0].matched_card_txn_id is not None
    assert loser[0].matched_card_txn_id is None


def test_refund_matches_card_credit(db_session, test_user, member, imp):
    card = _card(db_session, test_user)
    credit = _charge(db_session, test_user, card, date(2026, 4, 3), "-8.00")
    refund = models.AmazonRefund(
        user_id=test_user.id, member_id=member.id, import_id=imp.id, order_id="111-0000000-0000009",
        asin="B000TEST01", amount=Decimal("8.00"), refund_date=date(2026, 4, 2),
    )
    db_session.add(refund)
    db_session.commit()
    stats = rematch(db_session, test_user.id)
    assert stats.matched_refunds == 1
    assert refund.matched_card_txn_id == credit.id


def test_amazon_store_card_payments_are_not_retail_charges():
    """Paying the Amazon Store Card shows up with Amazon in the text but is a
    bill payment, not an order, so it never counts as an Amazon charge."""
    for text in ("AMAZON STORE CARD PAYMNT", "SYNCB/AMAZON PYMT", "Amazon Store Card Payment - Thank You",
                 "SYNCB AMAZON"):
        assert not is_amazon_retail(text), text
    assert is_amazon_retail("AMAZON.COM*AB12C AMZN.COM/BILL WA")
