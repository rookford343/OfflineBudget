"""The daily email's "since last email" lines (metric_diff.since_last_email).

Invented figures only. "Today" is pinned to 2026-11-02 by test_parity_headline.
"""
import re
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

from backend import models, schemas
from backend.services import metric_history
from backend.services.metric_diff import since_last_email
from backend.services.metric_history import collect_headline_metrics, record_snapshot
from backend.services.summary_generator import generate_daily_summary
from backend.tests.test_parity_headline import TODAY, _headline_fixture, _pin_today

D = Decimal
PREV = datetime(2026, 11, 1, 12, 0)


def _world(db, monkeypatch, *, email_snapshot=True):
    _pin_today(monkeypatch, TODAY)
    user, checking = _headline_fixture(db)
    user.email = "reader@example.com"
    db.commit()
    if email_snapshot:
        record_snapshot(db, user, "email", as_of=TODAY, now=PREV)
    return user, checking


def _add_pending(db, user, n):
    visa = db.query(models.CreditCard).filter_by(name="Test Visa").one()
    for i in range(n):
        db.add(models.CardPendingTransaction(
            user_id=user.id, card_id=visa.id, external_id=f"p-{i}", date=TODAY,
            amount=D("10.00") + i, merchant=f"Example Shop Number {i} Of The Town",
            synced_at=datetime(2026, 11, 2, 8, 0),
        ))
    db.commit()


def _since(db, user):
    return since_last_email(db, user, collect_headline_metrics(db, user, TODAY))


def _set_previous(db, user, key, delta):
    """Make the stored email reading `delta` below today's figure."""
    now_value = {r.key: r.value for r in collect_headline_metrics(db, user, TODAY)}[key]
    snap = metric_history.latest_snapshot(db, user.id, "email")
    row = next(r for r in snap.readings if r.metric_key == key)
    row.value = now_value - delta
    db.commit()


def test_since_line_under_a_moved_figure(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    _add_pending(db_session, user, 2)
    _set_previous(db_session, user, "safety_margin", D("-400.00"))
    since = _since(db_session, user)
    line = since["safety_margin"]
    assert line in ("+$400.00 since last email", "−$400.00 since last email")
    html, text = generate_daily_summary(db_session, user, since_lines=since)
    assert html.index("data-ob='margin-figure'") < html.index(line) < html.index("Lowest")
    assert f"\n    {line}\n" in text
    assert text.index("Safety margin:") < text.index(line)


def test_the_documented_line_for_a_400_dollar_drop(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    _add_pending(db_session, user, 2)
    _set_previous(db_session, user, "safety_margin", D("-400.00"))
    line = _since(db_session, user)["safety_margin"]
    assert line == "−$400.00 since last email"


def test_the_line_is_the_signed_amount_for_both_signs(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    _set_previous(db_session, user, "checking_balance", D("12.50"))
    assert _since(db_session, user)["checking_balance"] == "+$12.50 since last email"
    _set_previous(db_session, user, "checking_balance", D("-12.50"))
    assert _since(db_session, user)["checking_balance"] == "−$12.50 since last email"


def test_no_line_for_an_unmoved_figure(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    _add_pending(db_session, user, 1)
    _set_previous(db_session, user, "safety_margin", D("-400.00"))
    since = _since(db_session, user)
    assert "safety_margin" in since
    # Card pending charges never touch the checking balance: a real unmoved figure.
    assert "checking_balance" not in since


def test_a_cent_is_a_move_and_no_change_is_not(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    _add_pending(db_session, user, 1)
    _set_previous(db_session, user, "checking_balance", D("0.01"))
    assert _since(db_session, user)["checking_balance"] == "+$0.01 since last email"
    _set_previous(db_session, user, "checking_balance", D("0.00"))
    assert "checking_balance" not in _since(db_session, user)


def test_one_corrupt_reading_drops_only_its_own_line(db_session, monkeypatch):
    from backend.services import metric_diff
    user, _ = _world(db_session, monkeypatch)
    _set_previous(db_session, user, "safety_margin", D("-400.00"))
    _set_previous(db_session, user, "spendable_week", D("-25.00"))
    real = metric_diff.signed_money

    def flaky(amount):
        if abs(amount) == D("400.00"):
            raise RuntimeError("corrupt reading")
        return real(amount)

    monkeypatch.setattr(metric_diff, "signed_money", flaky)
    since = _since(db_session, user)
    assert "safety_margin" not in since
    assert "spendable_week" in since


def test_no_since_line_without_a_previous_email(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch, email_snapshot=False)
    record_snapshot(db_session, user, "sync", as_of=TODAY, now=PREV)  # a sync is not an email
    _add_pending(db_session, user, 2)
    assert _since(db_session, user) == {}
    html, text = generate_daily_summary(db_session, user, since_lines=_since(db_session, user))
    assert "since last email" not in html and "since last email" not in text






def test_every_mapped_figure_is_a_real_key():
    from backend.services import summary_generator as sg
    assert set(sg.SINCE_KEYS) <= set(metric_history.METRIC_KEYS)
    assert set(sg.SINCE_KEYS) == {
        sg.SINCE_SPENDABLE, sg.SINCE_MARGIN, sg.SINCE_NEXT_MONTH, sg.SINCE_QUARTER, sg.SINCE_CHECKING,
    }








# ── Every place a line is printed ────────────────────────────────────────────

def _marked():
    from backend.services.summary_generator import SINCE_KEYS
    return {k: f"MARK-{k}" for k in SINCE_KEYS}


def test_spendable_card_prints_its_line(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    html, text = generate_daily_summary(db_session, user, since_lines=_marked())
    # Restyle: Safety Margin leads the hero, Spendable follows it.
    assert html.index("data-ob='margin-figure'") < html.index("Spendable this week") < html.index("MARK-spendable_week")
    assert text.index("Safety margin:") < text.index("Spendable this week:") < text.index("    MARK-spendable_week\n")


def test_safety_margin_card_prints_its_line(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    html, text = generate_daily_summary(db_session, user, since_lines=_marked())
    assert html.index("data-ob='margin-figure'") < html.index("MARK-safety_margin") < html.index("Lowest")
    assert text.index("Safety margin:") < text.index("    MARK-safety_margin\n") < text.index("Monthly:")


def test_each_lowest_balance_row_prints_its_line(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    html, text = generate_daily_summary(db_session, user, since_lines=_marked())
    for body, nm_row, q_row in ((html, "Lowest next month", "Lowest in the next 3 months"),
                                (text, "  Lowest next month", "  Lowest in the next 3 months")):
        assert body.index(nm_row) < body.index("MARK-next_month_minimum") < body.index(q_row)
        assert body.index(q_row) < body.index("MARK-lookahead_minimum")
    assert "    MARK-next_month_minimum\n" in text and "    MARK-lookahead_minimum\n" in text


def test_lowest_row_lines_by_row_shape():
    from backend.services.summary_generator import _lowest_row_since
    both = {"next_month_minimum": "NM", "lookahead_minimum": "Q"}
    combined = "Lowest next month (December) and in the next 3 months"
    assert _lowest_row_since("Lowest next month (December)", both) == "NM"
    assert _lowest_row_since("Lowest in the next 3 months", both) == "Q"
    assert _lowest_row_since(combined, both) == "NM"
    assert _lowest_row_since(combined, {"lookahead_minimum": "Q"}) == "Q"
    assert _lowest_row_since("Lowest next month (December)", {"lookahead_minimum": "Q"}) is None
    assert _lowest_row_since(combined, {}) is None


def test_primary_checking_row_prints_its_line(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    html, text = generate_daily_summary(db_session, user, since_lines=_marked())
    assert html.index("Checking") < html.index("MARK-checking_balance") < html.index("Upcoming")
    assert text.index("CHECKING ACCOUNTS") < text.index("    MARK-checking_balance\n") < text.index("UPCOMING BILLS")
    # Only the primary checking carries it.
    assert text.count("MARK-checking_balance") == 1


# ── The send loop ────────────────────────────────────────────────────────────

def _run_send(db, monkeypatch, send):
    import backend.main as main
    if not db.query(models.AppSetting).filter_by(key="REPORT_RECIPIENTS").first():
        db.add(models.AppSetting(key="REPORT_RECIPIENTS", value="reader@example.com"))
        db.commit()

    class _Fixed(type(TODAY)):
        @classmethod
        def today(cls):
            return TODAY

    monkeypatch.setattr(main, "date", _Fixed)
    with patch("backend.database.SessionLocal", return_value=db), \
         patch.object(db, "close", lambda: None), \
         patch("backend.services.scheduler_state.succeeded_today",
               side_effect=lambda d, job, now=None: job == "bank_sync"), \
         patch("backend.services.email_service.send_email_via", send):
        main._send_daily_summaries()


def _email_count(db):
    return db.query(models.MetricSnapshot).filter_by(trigger="email").count()


def test_email_snapshot_saved_only_after_a_send(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch, email_snapshot=False)
    _run_send(db_session, monkeypatch, lambda db, to, *a, **kw: (False, "smtp down"))
    assert _email_count(db_session) == 0
    _run_send(db_session, monkeypatch, lambda db, to, *a, **kw: (True, None))
    assert _email_count(db_session) == 1


def test_the_email_carries_lines_and_still_goes_when_history_breaks(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    _add_pending(db_session, user, 2)
    _set_previous(db_session, user, "safety_margin", D("-400.00"))
    bodies = []

    def send(db, to, subject, html, text, *a, **kw):
        bodies.append(html)
        return (True, None)

    _run_send(db_session, monkeypatch, send)
    assert "since last email" in bodies[0]
    assert _email_count(db_session) == 2

    def boom(*a, **kw):
        raise RuntimeError("history broke")

    monkeypatch.setattr(metric_history, "collect_headline_metrics", boom)
    db_session.query(models.SchedulerRun).delete()
    db_session.commit()
    _run_send(db_session, monkeypatch, send)
    assert len(bodies) == 2 and "since last email" not in bodies[1]
    assert _email_count(db_session) == 2


# ── "What changed since last email" closing section ──────────────────────────

CHANGES_TITLE = "What changed since last email"


def _explained(db, user, keys=None, receipt_keys=frozenset()):
    from backend.services.metric_diff import explain_since_last_email
    return explain_since_last_email(
        db, user, collect_headline_metrics(db, user, TODAY), keys=keys, receipt_keys=receipt_keys,
    )


def _moved_world(db, monkeypatch, pending=2):
    user, _ = _world(db, monkeypatch)
    _add_pending(db, user, pending)
    _set_previous(db, user, "safety_margin", D("-400.00"))
    # The email's headline delta follows `safety_margin`; the weekly figure is
    # still stored as its own reading, and the receipt tests below ask for it.
    _set_previous(db, user, "safety_margin_week", D("-400.00"))
    return user


def test_section_follows_the_hero_with_label_delta_and_cause(db_session, monkeypatch):
    user = _moved_world(db_session, monkeypatch)
    # The keys the real email asks for: the weekly reading is not one of them.
    from backend.services.summary_generator import SINCE_KEYS
    changes = _explained(db_session, user, keys=SINCE_KEYS)
    html, text = generate_daily_summary(db_session, user, since_changes=changes)
    # Owner 2026-11-30: "what changed" is the LAST section, after the hero and everything else.
    assert html.index("data-ob='margin-figure'") < html.index("Checking Accounts") < html.index(CHANGES_TITLE)
    block = html[html.index(CHANGES_TITLE):]
    assert "Safety Margin" in block and "−$400.00" in block
    assert "(this week)" not in block
    assert "new pending Test Visa charges" in block
    tail = text[text.index(CHANGES_TITLE.upper()):]
    assert tail.rstrip().splitlines()[-1].startswith("    ")
    assert "Safety Margin" in tail and "−$400.00" in tail and "new pending Test Visa" in tail
    assert tail.index("Example Shop Number 0") < tail.index("Example Shop Number 1")


def test_no_section_without_a_previous_email_or_a_move(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch, email_snapshot=False)
    assert _explained(db_session, user) == []
    for changes in (None, [], _explained(db_session, user)):
        html, text = generate_daily_summary(db_session, user, since_changes=changes)
        assert CHANGES_TITLE not in html and CHANGES_TITLE.upper() not in text


def test_what_changed_is_the_last_section(db_session, monkeypatch):
    from backend.services.summary_generator import generate_weekly_digest
    user = _moved_world(db_session, monkeypatch)
    account = db_session.query(models.Account).first()
    digest = generate_weekly_digest(db_session, user, account.id)
    changes = _explained(db_session, user)
    html, text = generate_daily_summary(db_session, user, weekly_digest=digest, since_changes=changes)
    for body, title, heads in (
        (html, CHANGES_TITLE, ("Spending this month", "Credit Cards", "Weekly Digest")),
        (text, CHANGES_TITLE.upper(), ("SPENDING THIS MONTH", "CREDIT CARDS", "WEEKLY DIGEST")),
    ):
        for head in heads:
            assert head in body, head
            assert body.index(head) < body.index(title), head


def test_no_section_when_nothing_moved(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    changes = _explained(db_session, user)
    assert changes == []
    html, text = generate_daily_summary(db_session, user, since_changes=changes)
    assert CHANGES_TITLE not in html and CHANGES_TITLE.upper() not in text


def test_keys_limit_the_figures(db_session, monkeypatch):
    user = _moved_world(db_session, monkeypatch)
    assert [c.key for c in _explained(db_session, user, keys=("safety_margin_week",))] == ["safety_margin_week"]
    assert _explained(db_session, user, keys=("checking_balance",)) == []


def test_a_derived_figure_points_at_its_parent(db_session, monkeypatch):
    user = _moved_world(db_session, monkeypatch)
    _set_previous(db_session, user, "safety_margin", D("-400.00"))
    changes = {c.key: c for c in _explained(db_session, user)}
    parent = changes["safety_margin"]
    child = changes["safety_margin_week"]
    assert parent.causes[0].parent_key == ""
    assert [c.text for c in child.causes] == [f"Same causes as {parent.label}"]
    assert child.causes[0].parent_key == "safety_margin"


def test_more_than_five_items_are_capped(db_session, monkeypatch):
    user = _moved_world(db_session, monkeypatch, pending=8)
    changes = [c for c in _explained(db_session, user) if c.key == "safety_margin"]
    html, text = generate_daily_summary(db_session, user, since_changes=changes)
    block = html[html.index(CHANGES_TITLE):]
    assert block.count("Example Shop Number") == 5
    assert "and 3 more" in block and "and 3 more" in text
    assert "Example Shop Number 5" not in block


def _cause(head="", text="a cause", rows=(), short=""):
    from backend.services.metric_diff import Cause
    return Cause(text=text, amount=None, head=head, items=tuple(n for n, _ in rows), rows=tuple(rows), short=short)


def _chg(key, label, causes, delta="5.00"):
    from backend.services.metric_diff import EmailChange
    return EmailChange(key=key, label=label, delta=D(delta), causes=causes)


def test_a_vague_inherited_cause_is_filtered_out(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    vague = _cause(text="Card bills already charged changed", short="Card bills already charged changed")
    substantive = _cause(
        text="Jan 15 — CC Estimate: Test Visa −$40.00", short="Jan 15 — CC Estimate: Test Visa changed"
    )
    changes = [_chg("k1", "Figure A", [vague, substantive])]
    html, text = generate_daily_summary(db_session, user, since_changes=changes)
    html, text = html[html.index(CHANGES_TITLE):], text[text.index(CHANGES_TITLE.upper()):]
    assert "Card bills already charged changed" not in html
    assert "Card bills already charged changed" not in text
    assert "Jan 15 — CC Estimate: Test Visa −$40.00" in html
    assert "Jan 15 — CC Estimate: Test Visa −$40.00" in text


def test_a_grouped_head_cause_is_never_dropped_by_the_vague_filter(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    grouped = _cause(head="New pending charges", rows=[("Some Merchant", D("12.34"))])
    changes = [_chg("k1", "Figure A", [grouped])]
    html, text = generate_daily_summary(db_session, user, since_changes=changes)
    html, text = html[html.index(CHANGES_TITLE):], text[text.index(CHANGES_TITLE.upper()):]
    assert "New pending charges" in html and "New pending charges" in text
    assert "Some Merchant" in html and "Some Merchant" in text


def test_a_merchant_name_is_escaped(db_session, monkeypatch):
    user = _moved_world(db_session, monkeypatch, pending=1)
    db_session.query(models.CardPendingTransaction).update({"merchant": "Shop <b>Bold</b> & Sons"})
    db_session.commit()
    changes = _explained(db_session, user)
    html, _ = generate_daily_summary(db_session, user, since_changes=changes)
    assert "Shop &lt;b&gt;Bold&lt;/b&gt; &amp; Sons" in html
    assert "<b>Bold</b>" not in html


def test_the_email_still_goes_when_explaining_breaks(db_session, monkeypatch):
    from backend.services import metric_diff
    _moved_world(db_session, monkeypatch)
    bodies = []

    def send(db, to, subject, html, text, *a, **kw):
        bodies.append(html)
        return (True, None)

    def boom(*a, **kw):
        raise RuntimeError("explain broke")

    monkeypatch.setattr(metric_diff, "explain_since_last_email", boom)
    _run_send(db_session, monkeypatch, send)
    assert len(bodies) == 1 and CHANGES_TITLE not in bodies[0]
    assert "Sent by OfflineBudget" in bodies[0]
    # The since-lines and the email snapshot survive the failed explanation.
    assert "since last email" in bodies[0]
    assert _email_count(db_session) == 2


def _change(label="Figure", head="", text="a cause", rows=()):
    return _chg("safety_margin_week", label, [_cause(head=head, text=text, rows=rows)])


def test_a_figure_label_is_escaped(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    html, _ = generate_daily_summary(db_session, user, since_changes=[_change(label="Lab <b>X</b>")])
    assert "Lab &lt;b&gt;X&lt;/b&gt;" in html and "<b>X</b>" not in html


def test_a_grouped_cause_head_is_escaped(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    change = _change(head="Head <b>Y</b>", rows=[("Item One", D("1.00"))])
    html, _ = generate_daily_summary(db_session, user, since_changes=[change])
    assert "Head &lt;b&gt;Y&lt;/b&gt;" in html and "<b>Y</b>" not in html


def test_a_line_cause_text_is_escaped(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    html, _ = generate_daily_summary(db_session, user, since_changes=[_change(text="Cause <b>Z</b>")])
    assert "Cause &lt;b&gt;Z&lt;/b&gt;" in html and "<b>Z</b>" not in html


def test_the_text_body_shows_a_capped_grouped_cause(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    rows = [(f"Item Number {i}", D("1.00")) for i in range(8)]
    _, text = generate_daily_summary(
        db_session, user, since_changes=[_change(head="Grouped head", rows=rows)],
    )
    tail = text[text.index(CHANGES_TITLE.upper()):]
    assert "- Grouped head" in tail
    for i in range(5):
        assert f"Item Number {i}" in tail
    assert "Item Number 5" not in tail
    assert "    and 3 more" in tail


def _bump_old_receipt(db, user, key, amount):
    """Disturb the previous email reading's own receipt line (not just its
    headline value, which `_set_previous` already shifts) so a real math
    line exists between it and today's live receipt."""
    snap = metric_history.latest_snapshot(db, user.id, "email")
    row = next(r for r in snap.readings if r.metric_key == key)
    explain = schemas.Explanation.model_validate_json(row.explain_json)
    explain.rows[0].amount += amount
    row.explain_json = explain.model_dump_json()
    db.commit()


def test_receipt_key_carries_old_new_and_math(db_session, monkeypatch):
    # safety_margin_week's own tree is only "Safety Margin / weeks left", so
    # its receipt math is read from its parent safety_margin (DERIVED_FROM in
    # metric_diff). Bump the parent's stored row to get a real line.
    user = _moved_world(db_session, monkeypatch)
    _bump_old_receipt(db_session, user, "safety_margin", D("1.00"))
    changes = _explained(db_session, user, receipt_keys=frozenset({"safety_margin_week"}))
    change = next(c for c in changes if c.key == "safety_margin_week")
    assert change.old_value is not None and change.new_value is not None
    assert change.new_value - change.old_value == change.delta
    assert len(change.math) > 0


def test_non_receipt_keys_keep_the_old_defaults(db_session, monkeypatch):
    user = _moved_world(db_session, monkeypatch, pending=1)
    _set_previous(db_session, user, "next_month_minimum", D("-16.00"))
    changes = _explained(db_session, user, receipt_keys=frozenset({"safety_margin_week"}))
    other = next(c for c in changes if c.key == "next_month_minimum")
    assert other.old_value is None and other.new_value is None and other.math == ()


def test_receipt_key_keeps_its_own_causes_even_with_its_parent_also_listed(db_session, monkeypatch):
    user = _moved_world(db_session, monkeypatch)
    _set_previous(db_session, user, "safety_margin", D("-400.00"))
    changes = {c.key: c for c in _explained(db_session, user, receipt_keys=frozenset({"safety_margin_week"}))}
    child = changes["safety_margin_week"]
    assert child.causes[0].parent_key == ""
    assert not any(c.text.startswith("Same causes as") for c in child.causes)


def test_a_broken_math_lines_call_drops_only_the_math(db_session, monkeypatch):
    from backend.services import metric_diff
    user = _moved_world(db_session, monkeypatch)

    def boom(*a, **kw):
        raise ValueError("bad receipt")

    monkeypatch.setattr(metric_diff, "math_lines", boom)
    changes = _explained(db_session, user, receipt_keys=frozenset({"safety_margin_week"}))
    change = next(c for c in changes if c.key == "safety_margin_week")
    assert change.old_value is not None and change.new_value is not None
    assert change.math == ()


def _bump_old_receipt_row(db, user, key, row_index, amount):
    """Like `_bump_old_receipt`, but a chosen row -- for proving a parent
    figure's own real itemized line (not just its first row) is what shows
    up in a derived figure's receipt math, not a generic restatement."""
    snap = metric_history.latest_snapshot(db, user.id, "email")
    row = next(r for r in snap.readings if r.metric_key == key)
    explain = schemas.Explanation.model_validate_json(row.explain_json)
    if isinstance(row_index, str):
        row_index = next(i for i, r in enumerate(explain.rows) if r.label == row_index)
    explain.rows[row_index].amount += amount
    row.explain_json = explain.model_dump_json()
    db.commit()


def test_receipt_math_comes_from_the_parent_when_the_childs_own_tree_is_thin(db_session, monkeypatch):
    """safety_margin_week's own Explanation is just "Safety Margin ÷ weeks
    left" (see weekly_explanation) -- divide and result rows are both
    skipped by math_lines, so its own tree alone can show at most one line,
    restating the parent's total. safety_margin (the parent) has the real
    itemized rows (budget_snapshot.py's ExplainBuilder for "safety_margin").
    Bumping two of the parent's stored rows proves the receipt's math comes
    from the parent's real lines, not the child's thin skeleton."""
    user = _moved_world(db_session, monkeypatch)
    # The rows after the low-point ladder: card bills subtracted, card bills charged added.
    _bump_old_receipt_row(db_session, user, "safety_margin", "This month's card bills", D("50.00"))
    _bump_old_receipt_row(db_session, user, "safety_margin", "Card bills already charged", D("-30.00"))
    changes = _explained(db_session, user, receipt_keys=frozenset({"safety_margin_week"}))
    change = next(c for c in changes if c.key == "safety_margin_week")
    labels = [m.label for m in change.math]
    assert "This month's card bills" in labels
    assert "Card bills already charged" in labels
    assert len(labels) >= 2
    assert "Safety Margin" not in labels


# ── The receipt block for Safety Margin ──────────────────────────────────────

def _receipt_chg(key, label, causes, math, old, new, delta):
    from backend.services.metric_diff import EmailChange
    return EmailChange(key=key, label=label, delta=D(delta), causes=causes,
                        old_value=D(old), new_value=D(new), math=tuple(math))


def _math_line(label, old, new, parts=()):
    from backend.schemas import HistoryMathLine, HistoryMathPart
    return HistoryMathLine(label=label, old=D(old) if old is not None else None,
                            new=D(new) if new is not None else None,
                            parts=[HistoryMathPart(label=n, delta=D(d)) for n, d in parts])


def test_receipt_figure_gets_its_own_breakdown(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    receipt = _receipt_chg(
        "safety_margin", "Safety Margin",
        [_cause(text="new pending Test Visa charge")],
        [_math_line("Pending charges", "0.00", "400.00")],
        old="1234.56", new="834.56", delta="-400.00",
    )
    html, text = generate_daily_summary(db_session, user, since_changes=[receipt])
    block = html[html.index(CHANGES_TITLE):]
    assert "$1,234.56" in block and "$834.56" in block and "−$400.00" in block
    assert "Activity behind this" in block and "new pending Test Visa charge" in block
    tail = text[text.index(CHANGES_TITLE.upper()):]
    assert "Change: −$400.00" in tail and "$1,234.56" in tail and "$834.56" in tail


def test_receipt_only_change_still_renders_the_section(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    receipt = _receipt_chg("safety_margin", "Safety Margin", [_cause(text="a cause")],
                           [], old="100.00", new="50.00", delta="-50.00")
    html, text = generate_daily_summary(db_session, user, since_changes=[receipt])
    assert CHANGES_TITLE in html and CHANGES_TITLE.upper() in text
    assert " · " not in html[html.index(CHANGES_TITLE):]  # no empty shared top-line


def test_no_receipt_section_when_safety_margin_did_not_move(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    other = _chg("k1", "Figure A", [_cause(text="a cause")])
    html, text = generate_daily_summary(db_session, user, since_changes=[other])
    assert "At a glance" not in html and "Change:" not in text


def test_receipt_activity_is_capped_with_an_and_more_line(db_session, monkeypatch):
    from backend.services.summary_generator import CHANGES_MAX_REASONS
    user, _ = _world(db_session, monkeypatch)
    causes = [_cause(text=f"Reason number {i}") for i in range(CHANGES_MAX_REASONS + 2)]
    receipt = _receipt_chg("safety_margin", "Safety Margin", causes, [],
                           old="100.00", new="50.00", delta="-50.00")
    html, text = generate_daily_summary(db_session, user, since_changes=[receipt])
    for body in (html, text):
        assert f"Reason number {CHANGES_MAX_REASONS - 1}" in body
        assert f"Reason number {CHANGES_MAX_REASONS}" not in body
        assert "and 2 more" in body


def test_a_same_causes_placeholder_never_renders_in_activity(db_session, monkeypatch):
    from backend.services.metric_diff import Cause
    user, _ = _world(db_session, monkeypatch)
    placeholder = Cause(text="Same causes as Parent Figure", amount=None, parent_key="parent")
    receipt = _receipt_chg("safety_margin", "Safety Margin", [placeholder, _cause(text="Real reason")], [],
                           old="100.00", new="50.00", delta="-50.00")
    html, text = generate_daily_summary(db_session, user, since_changes=[receipt])
    assert "Same causes as" not in html and "Same causes as" not in text
    assert "Real reason" in html and "Real reason" in text


def test_receipt_text_is_escaped(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    receipt = _receipt_chg("safety_margin", "Safety Margin",
                           [_cause(text="Shop <b>Bold</b>")], [], old="100.00", new="50.00", delta="-50.00")
    html, _ = generate_daily_summary(db_session, user, since_changes=[receipt])
    assert "Shop &lt;b&gt;Bold&lt;/b&gt;" in html and "<b>Bold</b>" not in html


def test_math_figures_one_sided_and_no_change():
    from backend.services.summary_generator import _math_figures
    from backend.services.metric_diff import money, signed_money
    assert _math_figures(None, D("20.00"), money, signed_money) == f"added, {money(D('20.00'))}"
    assert _math_figures(D("20.00"), None, money, signed_money) == f"removed, was {money(D('20.00'))}"
    assert _math_figures(D("20.00"), D("20.00"), money, signed_money) == f"{money(D('20.00'))}, no change"
    assert _math_figures(D("20.00"), D("30.00"), money, signed_money) == f"{money(D('20.00'))} → {money(D('30.00'))}"


def test_math_figures_shows_a_minus_sign_for_a_negative_value():
    # money() alone is unsigned (f"${{abs(amount):,.2f}}"); a negative
    # snapshot value must still read as negative, not as a healthy positive
    # figure -- Safety Margin legitimately goes negative in production.
    from backend.services.summary_generator import _math_figures
    from backend.services.metric_diff import money, signed_money
    assert _math_figures(D("-20.00"), D("5.00"), money, signed_money) == f"−{money(D('-20.00'))} → {money(D('5.00'))}"
    assert _math_figures(D("5.00"), D("-20.00"), money, signed_money) == f"{money(D('5.00'))} → −{money(D('-20.00'))}"
    assert _math_figures(None, D("-20.00"), money, signed_money) == f"added, −{money(D('-20.00'))}"
    assert _math_figures(D("-20.00"), None, money, signed_money) == f"removed, was −{money(D('-20.00'))}"


def test_receipt_header_shows_a_minus_sign_for_a_negative_old_or_new_value(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    receipt = _receipt_chg("safety_margin", "Safety Margin", [_cause(text="a cause")], [],
                           old="-50.00", new="30.00", delta="80.00")
    html, text = generate_daily_summary(db_session, user, since_changes=[receipt])
    block = html[html.index(CHANGES_TITLE):]
    # Must be the signed "−$50.00 → $30.00", not the unsigned "$50.00 →
    # $30.00" money() alone would silently produce for a negative old_value.
    assert "Safety Margin: −$50.00 → $30.00 (+$80.00)" in block
    tail = text[text.index(CHANGES_TITLE.upper()):]
    assert "Safety Margin: −$50.00 → $30.00 (+$80.00)" in tail


def test_receipt_math_line_shows_a_minus_sign_for_a_negative_value(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    receipt = _receipt_chg(
        "safety_margin", "Safety Margin", [_cause(text="a cause")],
        [_math_line("Checking balance", "-10.00", "40.00")],
        old="100.00", new="150.00", delta="50.00",
    )
    html, text = generate_daily_summary(db_session, user, since_changes=[receipt])
    block = html[html.index(CHANGES_TITLE):]
    assert "−$10.00 → $40.00" in block
    assert "$10.00 → $40.00" not in block.replace("−$10.00 → $40.00", "")
    tail = text[text.index(CHANGES_TITLE.upper()):]
    assert "Checking balance: +$50.00 (−$10.00 → $40.00)" in tail


def test_safety_margin_gets_the_full_receipt_end_to_end(db_session, monkeypatch):
    from backend.services.summary_generator import SINCE_RECEIPT_KEYS
    user = _moved_world(db_session, monkeypatch)
    # safety_margin_week's math is sourced from its parent safety_margin (see
    # _receipt_math), so bump the parent's stored row to get a real line --
    # same reason test_receipt_key_carries_old_new_and_math (Task 1) does.
    _bump_old_receipt(db_session, user, "safety_margin", D("1.00"))
    changes = _explained(db_session, user, keys=None, receipt_keys=SINCE_RECEIPT_KEYS)
    html, text = generate_daily_summary(db_session, user, since_changes=changes)
    block = html[html.index(CHANGES_TITLE):]
    assert "At a glance" in block and "Safety Margin" in block and "Change" in block
    assert "Change:" in text[text.index(CHANGES_TITLE.upper()):]


def test_the_send_loop_gives_safety_margin_the_full_receipt(db_session, monkeypatch):
    user = _moved_world(db_session, monkeypatch)
    # Bump the parent's row -- safety_margin_week's math is sourced from it.
    _bump_old_receipt(db_session, user, "safety_margin", D("1.00"))
    bodies = []

    def send(db, to, subject, html, text, *a, **kw):
        bodies.append(html)
        return (True, None)

    _run_send(db_session, monkeypatch, send)
    assert "At a glance" in bodies[0]


# ── Receipts (section A) then bridge bars (section B) ────────────────────────

def _section(db_session, user, changes):
    html, text = generate_daily_summary(db_session, user, since_changes=changes)
    return html[html.index(CHANGES_TITLE):], text[text.index(CHANGES_TITLE.upper()):]


def _two_line_receipt(key="safety_margin", label="Safety Margin", old="1000.00", new="700.00"):
    return _receipt_chg(
        key, label, [_cause(text="Jan 15 — bill X changed by $5.00")],
        [_math_line("New charges", "125.00", "0.00", parts=[("Shop One", "-125.00")]),
         _math_line("Estimate", "175.00", "0.00")],
        old=old, new=new, delta=str(D(new) - D(old)),
    )


def test_section_a_rows_and_change_row(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    receipt = _receipt_chg(
        "safety_margin", "Safety Margin", [_cause(text="a cause")],
        [_math_line("New charges", "125.00", "0.00", parts=[("Shop One", "-125.00")]),
         _math_line("Estimate", "200.00", "0.00")],
        old="1840.00", new="1515.00", delta="-325.00",
    )
    html, text = _section(db_session, user, [receipt])
    a = html[:html.index("At a glance")]
    assert "Safety Margin: $1,840.00 → $1,515.00 (−$325.00)" in a
    assert "New charges" in a and "Estimate" in a and "Shop One −$125.00" in a
    assert "#b42318" in a  # down change is red
    change_row = re.search(r"<tr><td[^>]*>Change</td><td[^>]*>(.*?)</td></tr>", a)
    assert change_row and "−$325.00" in change_row.group(0)
    assert "font-weight:600" in change_row.group(0) and "#b42318" in change_row.group(0)
    assert "  Change: −$325.00" in text
    assert "  New charges: −$125.00 (" in text


def test_activity_behind_this_listed(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    one = _two_line_receipt()
    two = _receipt_chg("checking_balance", "Checking", [_cause(text="Only checking cause")], [],
                       old="50.00", new="40.00", delta="-10.00")
    html, text = _section(db_session, user, [one, two])
    assert html.count("Activity behind this") == 2
    assert html.index("bill X changed") < html.index("Only checking cause")
    assert text.count("Activity behind this") == 2
    # no math: header + activity only, no Change row for it
    tail = html[html.index("Checking: $50.00"):html.index("At a glance")]
    assert "Change</td>" not in tail and "Only checking cause" in tail


def test_section_b_after_a_and_skips_figures_without_math(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    one = _two_line_receipt()
    two = _receipt_chg("checking_balance", "Checking", [_cause(text="c")], [],
                       old="50.00", new="40.00", delta="-10.00")
    html, _ = _section(db_session, user, [one, two])
    glance = html.index("At a glance")
    assert html.rindex("Activity behind this") < glance
    b = html[glance:]
    assert "Safety Margin" in b and "Checking" not in b
    assert "Last email" in b and "<b>Now</b>" in b
    assert html.count("At a glance") == 1
    no_math, _ = _section(db_session, user, [two])
    assert "At a glance" not in no_math


def _bars(html):
    """Each bar table in the "At a glance" part as (left %, fill %, fill color, right %);
    an absent spacer is 0, a 2px marker has fill "2px"."""
    out = []
    for table in re.findall(r"<table[^>]*><tr>((?:<td[^>]*>&nbsp;</td>)+)</tr></table>", html[html.index("At a glance"):]):
        left = right = 0.0
        fill, color, seen = None, None, False
        for attrs in re.findall(r"<td ([^>]*)>&nbsp;</td>", table):
            width = re.search(r"width='([\d.]+%?)'", attrs).group(1)
            if "bgcolor" in attrs:
                fill, color, seen = width, re.search(r"bgcolor='(#\w+)'", attrs).group(1), True
            elif seen:
                right = float(width.rstrip("%"))
            else:
                left = float(width.rstrip("%"))
        out.append((left, fill, color, right))
    return out


def test_bridge_bars_have_exact_positions_and_colors(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    receipt = _receipt_chg(
        "safety_margin", "Safety Margin", [],
        [_math_line("Charges", "200.00", "0.00"), _math_line("Estimate", "100.00", "0.00"),
         _math_line("Already counted", "50.00", "50.00")],
        old="1000.00", new="700.00", delta="-300.00",
    )
    html, _ = _section(db_session, user, [receipt])
    assert _bars(html) == [
        (0.0, "100%", "#94a3b8", 0.0),   # Last email: 0 -> 1,000
        (80.0, "20%", "#e5484d", 0.0),   # 1,000 -> 800
        (70.0, "10%", "#e5484d", 20.0),  # 800 -> 700
        (70.0, "2", "#94a3b8", 29.0),    # $0 line: 2px neutral marker at 700
        (0.0, "70%", "#2563eb", 30.0),   # Now: 0 -> 700
    ]
    # the spacer cells carry HTML width attributes as well as CSS
    assert "<td width='80%' style='width:80%;" in html


def test_bridge_zero_scale_and_negative_values_are_safe(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    zero = _receipt_chg("a", "Zeroes", [], [_math_line("Nothing", "0.00", "0.00")],
                        old="0.00", new="0.00", delta="0.00")
    neg = _receipt_chg("b", "Negative", [], [_math_line("Dip", "50.00", "-250.00")],
                       old="100.00", new="-200.00", delta="-300.00")
    html, _ = _section(db_session, user, [zero, neg])
    bars = _bars(html)
    assert len(bars) == 6
    for left, fill, _, right in bars:
        width = 2.0 if fill == "2" else float(fill.rstrip("%"))
        assert 0 <= left <= 100 and 0 <= right <= 100
        if fill != "2":
            assert abs(left + width + right - 100) < 0.05
    assert "nan" not in html.lower() and "inf" not in html.lower()


def test_a_flat_change_row_reads_without_a_plus(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    receipt = _receipt_chg("a", "Flat", [], [_math_line("Up", "0.00", "5.00"), _math_line("Down", "5.00", "0.00")],
                           old="10.00", new="10.00", delta="0.00")
    html, text = _section(db_session, user, [receipt])
    assert "  Change: $0.00" in text and "+$0.00" not in html and "+$0.00" not in text


def test_text_version_has_no_bars(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    _, text = _section(db_session, user, [_two_line_receipt()])
    assert "At a glance" not in text and "Last email" not in text and "<" not in text
    assert text.splitlines()[2].startswith("  ")  # indented under the header


def test_negative_value_keeps_minus(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    receipt = _receipt_chg("safety_margin", "Safety Margin", [], [_math_line("Dip", "50.00", "-250.00")],
                           old="100.00", new="-200.00", delta="-300.00")
    html, text = _section(db_session, user, [receipt])
    assert "$100.00 → −$200.00 (−$300.00)" in html and "−$200.00" in html[html.index("At a glance"):]
    assert "$100.00 → −$200.00 (−$300.00)" in text


def test_html_escapes_labels(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    receipt = _receipt_chg("safety_margin", "Fig <i>X</i>", [], [_math_line("Line <u>Y</u>", "0.00", "5.00",
                           parts=[("Part <s>Z</s>", "5.00")])], old="1.00", new="6.00", delta="5.00")
    html, _ = _section(db_session, user, [receipt])
    for raw in ("<i>X</i>", "<u>Y</u>", "<s>Z</s>"):
        assert raw not in html
    assert "Fig &lt;i&gt;X&lt;/i&gt;" in html and "Line &lt;u&gt;Y&lt;/u&gt;" in html
    assert "Part &lt;s&gt;Z&lt;/s&gt;" in html


def test_one_figure_failing_to_render_leaves_the_others(db_session, monkeypatch):
    from backend.services import summary_generator as sg
    user, _ = _world(db_session, monkeypatch)
    good = _two_line_receipt()
    bad = _receipt_chg("checking_balance", "Broken Figure", [_cause(text="x")],
                       [_math_line("Line", "0.00", "5.00")], old="1.00", new="6.00", delta="5.00")
    real = sg._receipt_block

    def flaky(ch, *a, **kw):
        if ch.label == "Broken Figure":
            raise RuntimeError("render broke")
        return real(ch, *a, **kw)

    monkeypatch.setattr(sg, "_receipt_block", flaky)
    html, text = _section(db_session, user, [bad, good])
    assert "Safety Margin" in html and "At a glance" in html and "Broken Figure" not in html
    assert "Broken Figure" not in text and "Safety Margin" in text


def test_every_figure_failing_drops_the_section_not_the_email(db_session, monkeypatch):
    from backend.services import summary_generator as sg

    def boom(*a, **kw):
        raise RuntimeError("render broke")

    monkeypatch.setattr(sg, "_bridge_block", boom)
    user, _ = _world(db_session, monkeypatch)
    html, text = generate_daily_summary(db_session, user, since_changes=[_two_line_receipt()])
    assert CHANGES_TITLE not in html and CHANGES_TITLE.upper() not in text
    assert "Sent by OfflineBudget" in html


def test_the_share_row_has_no_old_to_new_detail(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    receipt = _receipt_chg(
        "spendable_week", "Spendable", [],
        [_math_line("Bills", "10.00", "15.00"), _math_line("This week's share", "0.00", "-8.00")],
        old="100.00", new="97.00", delta="-3.00",
    )
    html, text = _section(db_session, user, [receipt])
    assert "Bills" in text and "$10.00 → $15.00" in text
    share = text[text.index("This week's share"):].splitlines()[0]
    assert share.strip() == "This week's share: −$8.00"
    a = html[:html.index("At a glance")]
    assert "$0.00 → −$8.00" not in a and "$0.00 → $-8.00" not in a


# ── Task 3: folded figures and signed activity ───────────────────────────────

def _fold_pair(causes=None, **over):
    causes = causes if causes is not None else [_cause(text="shared reason")]
    lines = [_math_line("Lowest point", "900.00", "1100.00")]
    a = _receipt_chg("safety_margin", "Safety Margin", causes, lines, old="1000.00", new="1200.00", delta="200.00")
    b = _receipt_chg("lowest_next_month", "Lowest next month", causes, lines, old="800.00", new="1000.00", delta="200.00")
    return a, b


def test_identical_figures_fold_into_one_receipt(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    a, b = _fold_pair()
    html, text = _section(db_session, user, [a, b])
    assert html.count("Activity behind this") == 1 and text.count("Activity behind this") == 1
    assert html.count("Change</td>") == 1
    assert "Safety Margin: $1,000.00 → $1,200.00" in html and "Lowest next month: $800.00 → $1,000.00" in html
    assert "each +$200.00" in html and "each +$200.00" in text
    assert "Safety Margin: $1,000.00 → $1,200.00 (" not in html  # no per-figure delta when folded


def test_different_deltas_do_not_fold(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    a, _b = _fold_pair()
    c = _receipt_chg("lowest_next_month", "Lowest next month", a.causes,
                     [_math_line("Lowest point", "900.00", "1150.00")], old="800.00", new="1050.00", delta="250.00")
    html, text = _section(db_session, user, [a, c])
    assert html.count("Activity behind this") == 2 and "each " not in html
    # same delta but different causes does not fold either
    d = _receipt_chg("lowest_next_month", "Lowest next month", [_cause(text="another reason")],
                     a.math, old="800.00", new="1000.00", delta="200.00")
    html, _ = _section(db_session, user, [a, d])
    assert html.count("Activity behind this") == 2 and "each " not in html


def test_folded_group_one_bridge_chart(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    a, b = _fold_pair()
    html, _ = _section(db_session, user, [a, b])
    glance = html[html.index("At a glance"):]
    assert glance.count("Last email") == 1
    assert "Safety Margin" in glance and "Lowest next month" in glance
    assert "$1,000.00" in glance and "$800.00" not in glance  # the first figure's numbers


def test_fold_with_different_math_labels_notes_the_others(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    a, b = _fold_pair()
    b2 = _receipt_chg(b.key, b.label, b.causes, [_math_line("Other line", "0.00", "200.00")],
                      old="800.00", new="1000.00", delta="200.00")
    html, text = _section(db_session, user, [a, b2])
    assert html.count("Activity behind this") == 1
    assert "Lowest point" in html and "Other line" not in html
    assert "Same change for: Lowest next month" in html and "Same change for: Lowest next month" in text


def test_fold_text_version_has_no_bars_and_lists_each_figure(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    a, b = _fold_pair()
    _html, text = _section(db_session, user, [a, b])
    assert "At a glance" not in text
    assert "Safety Margin: $1,000.00 → $1,200.00" in text and "Lowest next month: $800.00 → $1,000.00" in text
    assert text.count("  Change: +$200.00") == 1


def test_a_fold_group_failing_falls_back_to_each_figure_alone(db_session, monkeypatch):
    from backend.services import summary_generator as sg
    user, _ = _world(db_session, monkeypatch)
    a, b = _fold_pair()
    real = sg._receipt_block

    def flaky(ch, *args, group=None, **kw):
        if group and len(group) > 1:
            raise RuntimeError("fold broke")
        return real(ch, *args, group=group, **kw)

    monkeypatch.setattr(sg, "_receipt_block", flaky)
    html, _ = _section(db_session, user, [a, b])
    assert "Safety Margin" in html and "Lowest next month" in html and "each " not in html


def _flow_cause(head, rows, flow):
    from backend.services.metric_diff import Cause
    return Cause(text=f"{head}: x", amount=None, head=head, items=tuple(n for n, _ in rows),
                 rows=tuple((n, D(a)) for n, a in rows), flow=flow)


def test_activity_deposit_shows_plus_and_charge_shows_minus(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    causes = [
        # checking: stored positive = money in, negative = money out
        _flow_cause("pending Main Checking charges dropped", [("Payroll", "500.00"), ("Rent", "-300.00")], 1),
        # card: stored positive = charge (out), negative = refund (in)
        _flow_cause("new Sapphire transactions", [("Coffee", "4.50"), ("Returned Shoes", "-60.00")], -1),
    ]
    r = _receipt_chg("safety_margin", "Safety Margin", causes, [], old="100.00", new="50.00", delta="-50.00")
    html, text = _section(db_session, user, [r])
    for body in (html, text):
        assert "Payroll +$500.00" in body and "Rent −$300.00" in body
        assert "Coffee −$4.50" in body and "Returned Shoes +$60.00" in body


def test_activity_rows_without_a_flow_stay_unsigned(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    r = _receipt_chg("safety_margin", "Safety Margin",
                     [_cause(head="a head", rows=[("Thing", D("5.00"))])], [], old="100.00", new="50.00", delta="-50.00")
    html, _ = _section(db_session, user, [r])
    assert "Thing $5.00" in html


def test_activity_omits_line_cause_echoing_receipt_row(db_session, monkeypatch):
    user, _ = _world(db_session, monkeypatch)
    echo = _cause(text="Lowest point through Feb 25 +$200.00", short="Lowest point through Feb 25 changed")
    keep = _cause(text="Unrelated bill changed +$5.00", short="Unrelated bill changed")
    r = _receipt_chg("safety_margin", "Safety Margin", [echo, keep],
                     [_math_line("Lowest point through Feb 25", "900.00", "1100.00")],
                     old="1000.00", new="1200.00", delta="200.00")
    html, text = _section(db_session, user, [r])
    act = html[html.index("Activity behind this"):]
    assert "Lowest point through Feb 25 +$200.00" not in act and "Unrelated bill changed" in act
    assert "Unrelated bill changed" in text


# ── Format changes between emails ───────────────────────────────────────────

def _store_single_row(db, key, label="Old single row"):
    snap = metric_history.latest_snapshot(db, user_id_of(db), "email")
    row = next(r for r in snap.readings if r.metric_key == key)
    old = schemas.Explanation.model_validate_json(row.explain_json)
    row.explain_json = schemas.Explanation(
        title=old.title, result=old.result,
        rows=[schemas.ExplainRow(op="start", label=label, amount=old.result),
              schemas.ExplainRow(op="result", label=old.title, amount=old.result)],
    ).model_dump_json()
    db.commit()


def user_id_of(db):
    return db.query(models.User).first().id


def test_disjoint_breakdown_labels_give_one_short_line_and_no_receipt_rows(db_session, monkeypatch):
    from backend.services.metric_diff import FORMAT_CHANGED
    user = _moved_world(db_session, monkeypatch)
    _set_previous(db_session, user, "lookahead_minimum", D("-400.00"))
    _store_single_row(db_session, "lookahead_minimum")
    change = next(c for c in _explained(db_session, user, receipt_keys=frozenset({"lookahead_minimum"}))
                  if c.key == "lookahead_minimum")
    assert change.math == ()
    assert [c.text for c in change.causes] == [FORMAT_CHANGED]


def test_shared_breakdown_labels_keep_the_normal_receipt(db_session, monkeypatch):
    from backend.services.metric_diff import FORMAT_CHANGED
    user = _moved_world(db_session, monkeypatch)
    _bump_old_receipt_row(db_session, user, "safety_margin", "This month's card bills", D("-400.00"))
    changes = _explained(db_session, user, receipt_keys=frozenset({"safety_margin"}))
    change = next(c for c in changes if c.key == "safety_margin")
    assert [m.label for m in change.math] == ["This month's card bills"]
    assert FORMAT_CHANGED not in [c.text for c in change.causes]


def test_a_calculation_change_is_one_short_cause_in_the_email_only(db_session, monkeypatch):
    from backend.services.calc_version import CALC_VERSION
    user = _moved_world(db_session, monkeypatch)
    snap = metric_history.latest_snapshot(db_session, user.id, "email")
    snap.calc_version = CALC_VERSION - 2
    db_session.commit()
    change = next(c for c in _explained(db_session, user) if c.key == "safety_margin")
    texts = [c.text for c in change.causes]
    assert f"Calculation updated (v{CALC_VERSION - 2} → v{CALC_VERSION})" in texts
    assert not any(t.startswith("calculation changed") for t in texts)


def _explain_of(*rows):
    body = [schemas.ExplainRow(op=op, label=label, amount=D(amount)) for op, label, amount in rows]
    return schemas.Explanation(title="Safety Margin", result=D("0"), rows=body)


def _stored(explanation):
    row = models.MetricReading(metric_key="k", label="K", value=D("0"), explain_json=explanation.model_dump_json())
    return row


def test_swapped_rows_with_shared_unchanged_rows_count_as_a_format_change():
    from backend.services.metric_diff import _format_changed
    tail = [("subtract", "This month's card bills", "50"), ("add", "Card bills already charged", "10")]
    old = _explain_of(("start", "Lowest point through Feb 25", "1000"), *tail)
    new = _explain_of(("start", "Bank balance", "900"), ("add", "Money in", "200"),
                      ("subtract", "Bills", "100"), *tail)
    assert _format_changed(_stored(old), new)


def test_one_added_row_plus_a_moved_row_is_an_ordinary_change():
    from backend.services.metric_diff import _format_changed
    old = _explain_of(("start", "Bank balance", "900"), ("subtract", "Bills", "100"))
    new = _explain_of(("start", "Bank balance", "900"), ("subtract", "Bills", "150"), ("add", "Money in", "200"))
    assert not _format_changed(_stored(old), new)
    lone = _explain_of(("start", "Bank balance", "900"), ("subtract", "Bills", "100"), ("add", "Money in", "200"))
    assert not _format_changed(_stored(old), lone)
