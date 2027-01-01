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



def _safety_margin_change(db, user):
    return next(c for c in _explained(db, user, keys=SINCE_KEYS, receipt_keys=SINCE_RECEIPT_KEYS)
                if c.key == "safety_margin")


def test_a_non_derived_figure_with_a_reconciling_tree_gets_non_empty_math(db_session, monkeypatch):
    # safety_margin has no parent: bumping its own stored row by exactly the
    # amount its value moved makes its own tree reconcile to the delta.
    user = _moved_world(db_session, monkeypatch)
    _bump_old_receipt(db_session, user, "safety_margin", D("400.00"))
    change = _safety_margin_change(db_session, user)
    assert change.delta == D("-400.00")
    assert change.math, "a reconciling tree must produce receipt lines"
    assert _line_sum(change) == change.delta


def test_an_unreadable_parent_reading_empties_only_that_figures_math(db_session, monkeypatch):
    user = _moved_all(db_session, monkeypatch)
    before = {c.key: c.math for c in _explained(
        db_session, user, keys=SINCE_KEYS, receipt_keys=SINCE_RECEIPT_KEYS)}
    assert before["spendable_week"]
    snap = metric_history.latest_snapshot(db_session, user.id, "email")
    parent = next(r for r in snap.readings if r.metric_key == "left_to_spend")
    parent.explain_json = "{not json"
    db_session.commit()
    after = {c.key: c.math for c in _explained(
        db_session, user, keys=SINCE_KEYS, receipt_keys=SINCE_RECEIPT_KEYS)}
    assert after["spendable_week"] == ()
    for key in before:
        if key != "spendable_week":
            assert after[key] == before[key], key


def test_sub_cent_remainder_is_folded_into_the_last_line():
    lines = (
        schemas.HistoryMathLine(label="A", old=D("10.00"), new=D("10.00"), parts=[]),
        schemas.HistoryMathLine(label="B", old=D("100.000"), new=D("49.996"), parts=[]),
    )  # lines sum to -50.004; the delta is -50.00
    out = metric_diff._close_math(lines, "checking_balance", D("-50.00"), derived=False)
    assert out
    assert sum(((m.new or D(0)) - (m.old or D(0)) for m in out), D(0)) == D("-50.00")
    assert out[0] == lines[0]
