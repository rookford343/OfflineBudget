# Itemized Lowest Points Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Store each low point's explanation as a ladder of the forecast-walk entries that produce it, so the email's receipt diff names the exact items that moved it.
**Architecture:** New pure helper builds an `Explanation` from the walk days `_lookahead_window` already computed; `budget_snapshot` uses it for `lookahead_minimum`, `next_month_minimum`, and Safety Margin's start row. `metric_diff.math_lines` then yields per-item parts automatically.
**Tech Stack:** FastAPI/SQLAlchemy (uv), pytest.
**Spec:** `docs/superpowers/specs/2027-01-01-low-point-itemized-design.md` (read the worked example: Dec 31 paycheck estimate replaced by actual + posted transfer = +1,915.72).

## Global Constraints
- Every displayed number stays byte-identical (read docs/architecture.md "Rules for contributors" first; calc_guard tests must pass). Explanation shape only.
- The ladder must replay exactly to the reported low (`explain.replay`); otherwise fall back to today's single-row explanation for that figure. Never show a ladder that doesn't add up.
- No extra `build_forecast` call: read the `LookaheadWindow.days` (and Safety Margin's own walk) already built.
- Row labels are stable across days (no dates in row labels): `Checking now` (start), `Money in`, `Bills`, `Card payments`, `Other planned` (transfers out, one-offs, savings, anything else); omit zero rows. Put the low date in the row notes.
- Child label = `<entry name> (<Mon D>)` plus ` · estimate` when the entry is projected (not `is_actual`), so an estimate replaced by its actual diffs as two parts.
- Opening row must not churn on a plain day rollover: entries already reflected in the current checking balance are inside `Checking now`, not listed as children. Work out from forecast_engine how the walk anchors (projected_balance, is_actual, anchor_moved/anchor_delta) and document the rule you use in the report. If an anchor correction exists in the window, include it as a `Balance correction (<Mon D>)` child of `Other planned`.
- Safety Margin: only its start row (`Lowest point through …`) becomes the ladder; keep its add-back and card-bill rows unchanged below.
- Calc changelog: add a docs/architecture.md + calc_version.py entry noting the explanation shape change (value unchanged), following the existing convention (see test_changelog_dict_matches_doc).
- Commit on main, no push, no real amounts in messages, end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never touch data/budget.db.
- Gates: `uv run --locked ruff check .`; `uv run --locked python -c "import backend.main, cli.budget"`; `cd backend && uv run --locked python -m pytest -q`; `cd frontend && bun run test` (popups render explanations); `graphify update .`.

## Review Focus
1. Replay mismatch (e.g. floor-candidate vs real balance, locked payoff add-back) → single-row fallback, never a wrong ladder.
2. Day rollover with nothing new posted → email diff shows no spurious opening/child churn.
3. Estimate → actual swap yields two parts summing to the net (the worked example, as a test).
4. Low date moves between snapshots (items enter/leave the window) → still sums exactly; rows keep stable labels.
5. App popups (frontend explanation renderer) handle the deeper children lists without layout breakage.

---

### Task 1: Low-point ladder explanations
**Files:** Create `backend/services/low_point_explain.py` (`low_point_ladder(days, low_date, *, title, start_label="Checking now", note) -> schemas.Explanation | None`, returns None when it can't replay to the low); modify `backend/services/budget_snapshot.py` (~1195 Safety Margin start row, ~1256-1266 lookahead/next-month); `backend/services/calc_version.py`, `docs/architecture.md`; tests `backend/tests/test_low_point_ladder.py`.
- [ ] Failing tests: `test_ladder_replays_to_low`, `test_ladder_groups_rows_with_stable_labels`, `test_estimate_then_actual_diff_names_both` (build two ladders around the worked example, run `metric_diff.math_lines`, assert parts: paycheck estimate −6600, actual payroll +6515.72, transfer +2000, sum +1915.72), `test_rollover_without_new_activity_has_no_math_lines`, `test_replay_mismatch_falls_back_to_single_row`, `test_snapshot_values_unchanged` (parity: all headline values identical before/after on a fixture).
- [ ] Implement; gates; commit `feat(explain): itemize lowest points from the forecast walk`.
