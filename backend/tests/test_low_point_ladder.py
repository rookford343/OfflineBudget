"""A low point's explanation as a ladder of the forecast-walk entries behind it.

Invented figures only. The ladder must replay to the low, keep stable row
labels, and make the email receipt (metric_diff.math_lines) name the exact items
that moved a low.
"""
from datetime import date
from decimal import Decimal

from backend import schemas
from backend.services.explain import children_consistent, replay
from backend.services.low_point_explain import low_point_ladder
from backend.services.metric_diff import math_lines
from backend.tests.test_parity_headline import TODAY as HEADLINE_TODAY, _headline_fixture, _pin_today
from backend.services.budget_snapshot import compute_budget_snapshot

D = Decimal
AS_OF = date(2026, 12, 30)


def _t(name, amount, *, actual=False, **kw):
    amount = D(amount)
    return schemas.ForecastTransaction(
        name=name, amount=amount, type="income" if amount > 0 else "expense",
        category_name=None, is_actual=actual, **kw,
    )


def _walk(start, spec, first=AS_OF):
    """Days from `first`; spec = {day offset: [transactions]}. Balances are walked."""
    days, bal = [], D(start)
    n = max(spec) + 1 if spec else 1
    for i in range(n):
        txns = spec.get(i, [])
        bal += sum((t.amount for t in txns), D("0"))
        days.append(schemas.ForecastEntry(
            date=date.fromordinal(first.toordinal() + i), projected_balance=bal, transactions=txns))
    return days


def _ladder(days, low_date, **kw):
    return low_point_ladder(days, low_date, as_of=AS_OF, title="3-month lowest point", note="Lowest.", **kw)


def _mixed():
    return _walk("1000.00", {
        1: [_t("Paycheck", "500.00"), _t("Rent", "-300.00", recurring_item_id=1)],
        2: [_t("CC Payment: Visa", "-200.00", is_cc_payment=True, is_cc_locked=True),
            _t("Planned Transfer to Savings", "-50.00", is_transfer=True, is_planned_transfer=True),
            _t("Gift", "-25.00")],
        3: [_t("Refund", "10.00")],
    })


def test_ladder_replays_to_low():
    days = _mixed()
    ex = _ladder(days, days[3].date)
    assert ex is not None
    assert replay(ex) == ex.result == days[3].projected_balance
    assert children_consistent(ex)
    assert ex.rows[0].op == "start" and ex.rows[0].label == "Checking now"
    assert ex.rows[0].amount == days[0].projected_balance
    assert ex.rows[-1].op == "result"


def test_ladder_groups_rows_with_stable_labels():
    days = _mixed()
    ex = _ladder(days, days[3].date)
    labels = [r.label for r in ex.rows]
    assert labels == ["Checking now", "Money in", "Bills", "Card payments", "Other planned", "3-month lowest point"]
    money_in = ex.rows[1]
    assert [c.label for c in money_in.children] == [
        "Paycheck (Dec 31) · estimate", "Refund (Jan 2) · estimate"]
    other = ex.rows[4]
    assert {c.label for c in other.children} == {"Planned Transfer to Savings (Jan 1) · estimate", "Gift (Jan 1) · estimate"}
    # No dates in row labels; a low on an earlier day drops rows that no longer apply.
    short = _ladder(days, days[1].date)
    assert [r.label for r in short.rows] == ["Checking now", "Money in", "Bills", "3-month lowest point"]
    assert replay(short) == days[1].projected_balance


def test_low_on_the_opening_day_is_just_the_start():
    days = _mixed()
    ex = _ladder(days, AS_OF)
    assert [r.op for r in ex.rows] == ["start", "result"]
    assert replay(ex) == days[0].projected_balance


class _Pending:
    def __init__(self, description, amount):
        self.description, self.amount = description, D(amount)


def _bank_ladder(days, low_date, bank, pending=(), as_of=AS_OF):
    return low_point_ladder(days, low_date, as_of=as_of, title="t", note="n",
                            bank_balance=D(bank), pending_rows=list(pending))


def test_estimate_then_actual_diff_names_both():
    """Dan's real case. Before: payroll and a transfer are pending credits the
    walk does not count, and the Dec 31 paycheck estimate (unmatched, past
    dated) is still in the walk. After: both posted, the estimate matched. The
    bank balance reads the same both times."""
    as_of = date(2027, 1, 1)
    first = date(2026, 12, 30)
    rent = _t("Rent", "-3000.00", recurring_item_id=1)
    # walk balance at the close of Jan 1 = bank 9391.95 - 8515.72 (pending credits) + 6600 estimate
    before = _walk("876.23", {1: [_t("Danny's Paycheck 2", "6600.00", recurring_item_id=19)], 4: [rent]}, first=first)
    after = _walk("9391.95", {4: [rent]}, first=first)
    low = date(2027, 1, 3)
    pend = [_Pending("Payroll", "6515.72"), _Pending("Transfer from Savings", "2000.00")]
    old = _bank_ladder(before, low, "9391.95", pend, as_of)
    new = _bank_ladder(after, low, "9391.95", (), as_of)
    assert old is not None and new is not None
    assert replay(old) == before[4].projected_balance and replay(new) == after[4].projected_balance
    lines = math_lines(old, new)
    assert [l.label for l in lines] == ["Forecast adjustments to today", "Money in"]
    parts = {p.label: p.delta for l in lines for p in l.parts}
    assert parts == {
        "Payroll · pending deposit not counted": D("6515.72"),
        "Transfer from Savings · pending deposit not counted": D("2000.00"),
        "Danny's Paycheck 2 (Dec 31) · estimate": D("-6600.00"),
    }
    assert sum(parts.values()) == D("1915.72")
    assert new.result - old.result == D("1915.72")
    assert not any(l.label == "Bank balance" for l in lines)


def test_bill_posting_on_its_projected_date_names_both_lines():
    """Yesterday's ladder lists the bill as an estimate after today; today the
    bank holds it, so Bank balance falls and the bill's child leaves Bills."""
    bill = _t("Rent", "-300.00", recurring_item_id=1)
    yesterday = _walk("1000.00", {1: [bill], 3: [_t("Gift", "-10.00")]})
    today = _walk("700.00", {2: [_t("Gift", "-10.00")]}, first=date(2026, 12, 31))
    low = date(2027, 1, 2)
    old = _bank_ladder(yesterday, low, "1000.00")
    new = _bank_ladder(today, low, "700.00", as_of=date(2026, 12, 31))
    lines = {l.label: l for l in math_lines(old, new)}
    assert set(lines) == {"Bank balance", "Bills"}
    assert lines["Bank balance"].new - lines["Bank balance"].old == D("-300.00")
    assert [p.label for p in lines["Bills"].parts] == ["Rent (Dec 31) · estimate"]
    assert new.result == old.result


def test_other_difference_and_pending_charge_keep_the_ladder_replaying():
    days = _walk("1000.00", {1: [_t("Paycheck", "500.00")]})
    ex = _bank_ladder(days, days[1].date, "1040.00", [_Pending("Coffee", "-15.00")])
    assert replay(ex) == days[1].projected_balance
    adj = next(r for r in ex.rows if r.label == "Forecast adjustments to today")
    assert [c.label for c in adj.children] == ["Coffee · pending charge not counted", "Other difference"]
    assert adj.amount == D("-40.00") and children_consistent(ex)
    flat = _bank_ladder(days, days[1].date, "1000.00")
    assert [r.label for r in flat.rows][:2] == ["Bank balance", "Money in"]


def test_rollover_without_new_activity_has_no_math_lines():
    yesterday = _walk("1000.00", {1: [], 2: [_t("Rent", "-300.00", recurring_item_id=1)],
                                  4: [_t("Paycheck", "500.00")]})
    today = _walk("1000.00", {1: [_t("Rent", "-300.00", recurring_item_id=1)],
                              3: [_t("Paycheck", "500.00")]}, first=date(2026, 12, 31))
    low = date(2027, 1, 3)
    old = low_point_ladder(yesterday, low, as_of=AS_OF, title="t", note="n")
    new = low_point_ladder(today, low, as_of=date(2026, 12, 31), title="t", note="n")
    assert math_lines(old, new) == []


def test_replay_mismatch_falls_back_to_single_row():
    days = _mixed()
    # A balance the entries do not explain (no anchor flagged) -> no ladder at all.
    days[2] = days[2].model_copy(update={"projected_balance": days[2].projected_balance + D("7.00")})
    days[3] = days[3].model_copy(update={"projected_balance": days[3].projected_balance + D("7.00")})
    assert _ladder(days, days[3].date) is None
    assert _ladder(_mixed(), date(2020, 1, 1)) is None


def test_anchor_correction_becomes_a_child_of_other_planned():
    days = _mixed()
    fixed = days[1].model_copy(update={"projected_balance": days[1].projected_balance - D("40.00"),
                                       "anchor_moved": True, "anchor_delta": D("-40.00")})
    shifted = [days[0], fixed] + [d.model_copy(update={"projected_balance": d.projected_balance - D("40.00")}) for d in days[2:]]
    ex = _ladder(shifted, shifted[3].date)
    assert replay(ex) == shifted[3].projected_balance
    other = next(r for r in ex.rows if r.label == "Other planned")
    assert "Balance correction (Dec 31)" in [c.label for c in other.children]


def test_snapshot_values_unchanged(db_session, monkeypatch):
    """Explanation shape only: every headline value matches the pre-ladder build."""
    _pin_today(monkeypatch, HEADLINE_TODAY)
    user, checking = _headline_fixture(db_session)
    s = compute_budget_snapshot(db_session, user, checking.id, as_of=HEADLINE_TODAY)
    assert {k: str(getattr(s, k)) for k in (
        "safety_margin", "safety_margin_weekly", "safety_margin_today", "safety_margin_per_day",
        "lookahead_minimum", "lookahead_minimum_date", "next_month_minimum",
        "next_month_minimum_date", "left_to_spend", "spendable_today")} == {
        "safety_margin": "16251.56", "safety_margin_weekly": "3922.79", "safety_margin_today": "653.80",
        "safety_margin_per_day": "855.35", "lookahead_minimum": "16351.56",
        "lookahead_minimum_date": "2026-11-24", "next_month_minimum": "21176.95",
        "next_month_minimum_date": "2026-12-08", "left_to_spend": "2525.78", "spendable_today": "101.61"}
    for key, total in (("lookahead_minimum", s.lookahead_minimum), ("next_month_minimum", s.next_month_minimum),
                       ("safety_margin", s.safety_margin)):
        ex = s.explain[key]
        assert replay(ex) == ex.result == total
        assert children_consistent(ex)
    assert s.explain["lookahead_minimum"].rows[0].label == "Bank balance"
    assert s.explain["safety_margin"].rows[0].label == "Bank balance"


def _entry(day, balance, txns=(), moved=False, delta=None):
    return schemas.ForecastEntry(date=day, projected_balance=D(balance), transactions=list(txns),
                                 anchor_moved=moved, anchor_delta=delta)


def test_overdue_card_payoff_after_a_same_day_anchor_is_named():
    """A payoff due Dec 31, unpaid on Jan 2, is replanned onto today after
    today's auto anchor: it is in the walk balance, not in the bank's."""
    as_of = date(2027, 1, 2)
    payoff = _t("CC Payment: Visa", "-300.00", is_cc_payment=True, is_cc_locked=True)
    days = [
        _entry(date(2027, 1, 1), "1000.00", moved=True),
        _entry(as_of, "700.00", [payoff], moved=True, delta=D("5.00")),
        _entry(date(2027, 1, 3), "700.00"),
    ]
    ex = _bank_ladder(days, date(2027, 1, 3), "1000.00", as_of=as_of)
    assert replay(ex) == D("700.00")
    adj = next(r for r in ex.rows if r.label == "Forecast adjustments to today")
    assert [c.label for c in adj.children] == ["CC Payment: Visa · overdue, not posted yet"]
    assert adj.children[0].amount == D("-300.00")


def test_payoff_due_today_that_the_anchor_overrode_is_not_named():
    """The same payoff line, but the anchor already replaced the balance: the
    payoff is not in the walk balance, so nothing is named for it."""
    as_of = date(2027, 1, 2)
    payoff = _t("CC Payment: Visa", "-300.00", is_cc_payment=True, is_cc_locked=True)
    days = [_entry(date(2027, 1, 1), "1000.00", moved=True),
            _entry(as_of, "1000.00", [payoff], moved=True, delta=D("300.00"))]
    ex = _bank_ladder(days, as_of, "1000.00", as_of=as_of)
    assert [r.label for r in ex.rows] == ["Bank balance", "t"]


def test_a_bill_turning_due_unposted_does_not_move_rows():
    """Yesterday the bill was ahead; today its date arrived, it is still
    unposted (no anchor moved, bank unchanged): same row, same label."""
    bill = _t("Rent", "-300.00", recurring_item_id=1)
    yesterday = _walk("1000.00", {1: [bill], 3: [_t("Gift", "-10.00")]}, first=date(2026, 12, 31))
    today = _walk("1000.00", {0: [bill], 2: [_t("Gift", "-10.00")]}, first=date(2027, 1, 1))
    old = _bank_ladder(yesterday, date(2027, 1, 3), "1000.00", as_of=date(2026, 12, 31))
    new = _bank_ladder(today, date(2027, 1, 3), "1000.00", as_of=date(2027, 1, 1))
    assert replay(old) == replay(new)
    assert math_lines(old, new) == []
    assert "Rent (Jan 1) · estimate" in [c.label for r in new.rows if r.label == "Bills" for c in r.children]


def _fallback_snapshot(db_session, monkeypatch, ladder):
    from backend.services import budget_snapshot
    _pin_today(monkeypatch, HEADLINE_TODAY)
    user, checking = _headline_fixture(db_session)
    real = budget_snapshot.low_point_ladder
    monkeypatch.setattr(budget_snapshot, "low_point_ladder", lambda *a, **kw: ladder(real, *a, **kw))
    return compute_budget_snapshot(db_session, user, checking.id, as_of=HEADLINE_TODAY)


def _assert_single_rows(s):
    assert (s.safety_margin, s.lookahead_minimum, s.next_month_minimum) == (
        D("16251.56"), D("16351.56"), D("21176.95"))
    assert s.explain["safety_margin"].rows[0].label.startswith("Lowest point through")
    for key in ("lookahead_minimum", "next_month_minimum"):
        ex = s.explain[key]
        assert [r.label for r in ex.rows] == ["Lowest projected checking balance", ex.title]
        assert replay(ex) == ex.result
    assert replay(s.explain["safety_margin"]) == s.safety_margin


def test_snapshot_falls_back_to_single_rows_when_no_ladder(db_session, monkeypatch):
    _assert_single_rows(_fallback_snapshot(db_session, monkeypatch, lambda real, *a, **kw: None))


def test_snapshot_falls_back_when_a_ladder_disagrees_with_the_low(db_session, monkeypatch):
    def off_by_a_cent(real, *a, **kw):
        ex = real(*a, **kw)
        return ex.model_copy(update={"result": ex.result + D("0.01")})
    _assert_single_rows(_fallback_snapshot(db_session, monkeypatch, off_by_a_cent))


def test_only_the_overdue_payoff_is_named_beside_one_the_anchor_overrode():
    """Two locked payoff lines on today: one overdue and replanned (in the walk
    balance), one due today that the anchor overrode (not in it)."""
    as_of = date(2027, 1, 2)
    overdue = _t("CC Payment: Visa", "-300.00", is_cc_payment=True, is_cc_locked=True)
    overridden = _t("CC Payment: Amex", "-200.00", is_cc_payment=True, is_cc_locked=True)
    days = [
        _entry(date(2027, 1, 1), "1000.00", moved=True),
        _entry(as_of, "700.00", [overridden, overdue], moved=True, delta=D("5.00")),
        _entry(date(2027, 1, 3), "700.00"),
    ]
    ex = _bank_ladder(days, date(2027, 1, 3), "1000.00", as_of=as_of)
    assert replay(ex) == D("700.00")
    adj = next(r for r in ex.rows if r.label == "Forecast adjustments to today")
    assert [(c.label, c.amount) for c in adj.children] == [
        ("CC Payment: Visa · overdue, not posted yet", D("-300.00"))]
