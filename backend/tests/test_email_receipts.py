"""Every figure in the "What changed" section gets receipt math whose lines
add up exactly to its change. Invented figures only."""

from backend import schemas
from backend.services import metric_diff, metric_history
from backend.services.metric_diff import ADJUST_LABEL
from backend.services.summary_generator import SINCE_KEYS, SINCE_RECEIPT_KEYS
from backend.tests.test_email_since_lines import (
    D, _bump_old_receipt, _explained, _moved_world, _set_previous,
)


def _line_sum(change):
    return sum(((m.new or D(0)) - (m.old or D(0)) for m in change.math), D(0))


def _moved_all(db, monkeypatch):
    user = _moved_world(db, monkeypatch)
    for key in SINCE_KEYS:
        _set_previous(db, user, key, D("-7.00"))
    _bump_old_receipt(db, user, "safety_margin", D("1.00"))
    return user


def test_all_since_keys_get_receipts(db_session, monkeypatch):
    user = _moved_all(db_session, monkeypatch)
    changes = _explained(db_session, user, keys=SINCE_KEYS, receipt_keys=SINCE_RECEIPT_KEYS)
    assert {c.key for c in changes} == set(SINCE_KEYS)
    for c in changes:
        assert c.old_value is not None and c.new_value is not None
        assert c.new_value - c.old_value == c.delta


def test_receipt_math_sums_to_delta_for_each_figure(db_session, monkeypatch):
    user = _moved_all(db_session, monkeypatch)
    for c in _explained(db_session, user, keys=SINCE_KEYS, receipt_keys=SINCE_RECEIPT_KEYS):
        assert c.math == () or _line_sum(c) == c.delta, c.key


def test_derived_spendable_gets_share_row_that_closes_sum(db_session, monkeypatch):
    user = _moved_all(db_session, monkeypatch)
    change = next(c for c in _explained(
        db_session, user, keys=SINCE_KEYS, receipt_keys=SINCE_RECEIPT_KEYS) if c.key == "spendable_week")
    assert change.math
    assert _line_sum(change) == change.delta
    assert change.math[-1].label == ADJUST_LABEL["spendable_week"]
    assert change.math[-1].old == D(0) and change.math[-1].parts == []


def test_parent_math_without_remainder_gets_no_share_row(monkeypatch):
    line = schemas.HistoryMathLine(label="Bills", old=D("10.00"), new=D("15.00"), parts=[])
    out = metric_diff._close_math((line,), "spendable_week", D("5.00"), derived=True)
    assert out == (line,)


def test_unreconcilable_math_returns_empty():
    line = schemas.HistoryMathLine(label="Bills", old=D("10.00"), new=D("15.00"), parts=[])
    assert metric_diff._close_math((line,), "checking_balance", D("9.00"), derived=False) == ()
    assert metric_diff._close_math((line,), "checking_balance", D("5.00"), derived=False) == (line,)


def test_no_same_causes_placeholder_for_receipt_figures(db_session, monkeypatch):
    user = _moved_all(db_session, monkeypatch)
    for c in _explained(db_session, user, keys=SINCE_KEYS, receipt_keys=SINCE_RECEIPT_KEYS):
        assert not any(x.text.startswith("Same causes as") for x in c.causes), c.key


def test_missing_parent_reading_never_gives_a_non_adding_receipt(db_session, monkeypatch):
    user = _moved_all(db_session, monkeypatch)
    from backend.tests.test_parity_headline import TODAY
    readings = [r for r in metric_history.collect_headline_metrics(db_session, user, TODAY)
                if r.key != "left_to_spend"]
    changes = metric_diff.explain_since_last_email(
        db_session, user, readings, keys=SINCE_KEYS, as_of=TODAY, receipt_keys=SINCE_RECEIPT_KEYS)
    for c in changes:
        assert c.math == () or _line_sum(c) == c.delta, c.key

