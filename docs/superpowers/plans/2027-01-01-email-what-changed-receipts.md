# Email What-Changed Receipts + Bridge Bars Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Replace the email's "What changed since last email" body with per-figure receipts (section A) followed by per-figure bridge bars (section B).
**Architecture:** `explain_since_last_email` gives every shown figure its old/new value and reconciling math; `summary_generator._changes_section` renders A then B (HTML) and A only (text).
**Tech Stack:** FastAPI/SQLAlchemy (uv), pytest.
**Spec:** `docs/superpowers/specs/2027-01-01-email-what-changed-receipts-design.md`

## Global Constraints
- For every receipt, `sum(line change) == figure delta` exactly (Decimal). Line change = `(new or 0) - (old or 0)` of a `HistoryMathLine`.
- Display only: no change to metric values, snapshots, `since_last_email` one-liners, or any money calculation.
- HTML is inline-styled, table-based (no `position`, no flex/grid) so Gmail/Apple Mail render it; all text escaped with `html.escape`.
- Colors: down `#b42318` text / `#e5484d` bar; up `#067647` text / `#30a46c` bar; neutral `#94a3b8`; "Now" bar `#2563eb`; muted text `#64748b`.
- Values via existing `metric_diff.money/signed_money` and `_value_money` (keeps negative sign).
- Commit on main, no push, no real amounts in messages, end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never touch data/budget.db.
- Gates: `uv run --locked ruff check .`; `uv run --locked python -c "import backend.main, cli.budget"`; `cd backend && uv run --locked python -m pytest -q`; `graphify update .`.

## Review Focus
1. Derived figure (spendable_week from left_to_spend): rows + adjustment row sum to its own delta, even when parent reading missing (then: parent-less math or empty).
2. A figure whose math is empty/unreadable → header + activity only, no "Change" row mismatch, skipped in B.
3. Negative values (Safety Margin below zero) keep the minus sign; bar scale never divides by zero (all-zero rows).
4. One-sided lines (added/removed) render as "added, $X" / "removed, was $X" and still sum.
5. One figure's failure never drops the whole section (existing per-figure try/except stays).

---

### Task 1: Every shown figure gets reconciling receipt math
**Files:** `backend/services/metric_diff.py` (`explain_since_last_email`, `_receipt_math`), `backend/services/summary_generator.py` (`SINCE_RECEIPT_KEYS = frozenset(SINCE_KEYS)`), tests in `backend/tests/test_email_since_lines.py` (or new `backend/tests/test_email_receipts.py`).
**Produces:** each `EmailChange` for a key in `receipt_keys` has `old_value`, `new_value`, and `math` whose line changes sum exactly to `delta`. For a derived key whose math came from its parent, append one `schemas.HistoryMathLine(label=ADJUST_LABEL[key], old=Decimal(0), new=delta - sum(parent line changes), parts=[])` so the sum closes, only when that remainder is ≥ 1 cent. `ADJUST_LABEL = {"spendable_week": "This week's share", "spendable_today": "Today's share", "safety_margin_week": "This week's share", "safety_margin_today": "Today's share"}`. If math does not reconcile after that (any other key), return `()` for that figure's math (never a receipt that doesn't add up).
- [ ] Failing tests: `test_all_since_keys_get_receipts` (each moved figure has old/new/math), `test_receipt_math_sums_to_delta_for_each_figure`, `test_derived_spendable_gets_share_row_that_closes_sum`, `test_unreconcilable_math_returns_empty`, `test_no_same_causes_placeholder_for_receipt_figures`.
- [ ] Implement; full suite green (update existing tests that assumed only Safety Margin gets a receipt); commit `feat(email): receipt math for every changed figure`.

### Task 2: Render section A (receipts) then section B (bridge bars)
**Files:** `backend/services/summary_generator.py` (rewrite `_changes_section`, `_receipt_block`; drop the shared reasons list path and `_reasons` if unused), tests.
**Consumes:** Task 1's `EmailChange.math` on every figure.
- Section A per figure: header `<label>: <old> → <new> (<signed delta>)`; a table, one row per math line: label + signed change (colored), muted detail `old → new` via `_math_figures` and each part `label signed`; bold "Change" row = `signed_money(delta)`; then "Activity behind this" `<ul>` of that figure's own causes via `_cause_item` (cap `CHANGES_MAX_REASONS`, then "and N more"). No math → header + activity only.
- Section B (HTML only), heading "At a glance", per figure with math: rows "Last email" (old), each line, "Now" (new). Scale = max(|old|, |new|, running totals) per figure; each step bar is a 3-cell table row (spacer td, colored td, spacer td) with percentage widths from the running total before/after the step; $0 line → 2px neutral marker; guard zero scale.
- Text version: A only, indented.
- [ ] Failing tests: `test_section_a_rows_and_change_row`, `test_activity_behind_this_listed`, `test_section_b_after_a_and_skips_figures_without_math`, `test_bridge_widths_in_range_and_zero_scale_safe`, `test_text_version_has_no_bars`, `test_negative_value_keeps_minus`, `test_html_escapes_labels`.
- [ ] Implement; gates; commit `feat(email): what-changed receipts followed by bridge bars`.

---

### Task 3: Fold matching figures, signed activity (added 2027-01-01 after real-data preview)
Dan: "Do both and for the Activity behind this, I want to see + or - for the values." Real data showed three figures moving by the same amount with identical one-line receipts and identical activity lists.
**Files:** `backend/services/summary_generator.py` (`_changes_section`, `_activity`/`_cause_item` rendering), possibly `backend/services/metric_diff.py` (row signs), tests.
- **Fold:** figures with equal `delta` AND identical causes (same text/head/rows) fold into one receipt. Header: each figure on its own line `label: old → new`, then one shared `(signed delta)` line ("each +$X"); receipt rows from the first figure's math (identical labels only; if math labels differ, still fold but show the first's rows with a muted note "Same change for: <other labels>"); one "Activity behind this". Section B: one chart per fold group, using the first figure's old/new, titled with all labels. Text version mirrors this.
- **Signed activity:** every activity amount shows a sign: **+ money in** (deposits, transfers in, refunds/credits), **− money out** (charges, bills, transfers out), using `metric_diff.signed_money`. Determine each source's stored sign convention (checking transactions vs card transactions vs pending) and normalize at the row level so the rendered sign always means in/out. Line causes that already carry a signed change keep theirs.
- **Drop self-echo:** an activity line cause whose label matches one of that receipt's math line labels (e.g. "Lowest point through Feb 25 +$X") is omitted from activity.
- [ ] Failing tests: `test_identical_figures_fold_into_one_receipt`, `test_different_deltas_do_not_fold`, `test_folded_group_one_bridge_chart`, `test_activity_deposit_shows_plus_and_charge_shows_minus` (checking deposit, checking charge, card charge, card refund), `test_activity_omits_line_cause_echoing_receipt_row`, text-version fold test.
- [ ] Implement; gates; commit `feat(email): fold matching figures and sign activity amounts`.
