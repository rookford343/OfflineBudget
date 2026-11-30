# Snapshot Shows the True Low Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** The Household Snapshot's displayed lows must match the Forecast tab. Today the Snapshot hides the dip from a statement payment that is already locked in. On 2026-11-29 the Forecast showed $371.04 on Dec 25–30 after the Chase statement payment, while the Snapshot said "Lowest next month: Dec 31" and the weekly bar for that week skipped to Jan 1. The owner chose this on 2026-11-29: "Show true low, label it". The chart and the "Lowest" lines show the real low with a short cause note. Safety Margin keeps excluding the locked payment.

**Root cause:** `_lookahead_window` (`backend/services/budget_snapshot.py:198`) applies `floor_mask` (`backend/services/forecast_walk.py:63`) to both walks. The mask bars a locked card-payoff day, and every day after it until the next income day, from being the floor. This is the owner's 2026-08-14 rule, and it is still right for Safety Margin. It is now wrong for the DISPLAYED lows (`display_window`, `include_unbilled_card_bills=True`), which are meant to show "the same balances the Forecast tab draws".

**Architecture:** In `_lookahead_window`:
- When `include_unbilled_card_bills=True` (the display walk), the returned `mask` is all-True, so the minimum, the next-month minimum and the weekly lows read the true walk.
- Keep `floor_mask` as `locked_mask` on `LookaheadWindow`, used only to build the cause note.
- The Safety walk (`include_unbilled_card_bills=False`) is unchanged.

**Tech Stack:** FastAPI + pytest (uv); React 19 + TS + bun:test.

**Spec:** the owner's choice above, and `docs/architecture.md` (read it first; it covers money rules).

## Global Constraints

**Money logic**
- Safety Margin, Spendable, `safety_low` and anything else read from the Safety walk do not change. Verify this with a test.
- Bump `CALC_VERSION` 14→15 in `backend/services/calc_version.py`. The changelog entry, in the neighbors' style (lowercase, no trailing period): `the Dashboard's lowest points now include a statement payment that is already locked in, matching the Forecast tab; Safety Margin still leaves it out`.
- Add a matching bullet in `docs/architecture.md`, where the 2026-08-14 floor rule is described.

**Cause note**
- When a displayed low's date falls inside a locked dip (where `locked_mask` is False), set the note to `after the {card name} statement payment`. The card name is the one whose payoff started that dip, taken from the payoff transaction's `CC Payment: {name}` text, or from the card that `card_matches_description` matched. Otherwise the note is None.
- The note never contains an amount.

**Schema additions** (`backend/schemas.py`)
- `BudgetSnapshot.lookahead_minimum_note: Optional[str] = None`
- `BudgetSnapshot.next_month_minimum_note: Optional[str] = None`
- `WeeklyLow.note: Optional[str] = None`

**Out of scope (unchanged)**
- `floor_entries` and its readers, the risk banner and the weekly digest.
- Safety Margin.

**Repo rules**
- uv and bun only. Never touch `.db` files. Use made-up amounts.
- Commit to `main` and do not push.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Run backend tests with `cd backend && uv run --locked python -m pytest …`.
- Build the frontend only with `bunx vite build --outDir /tmp/ob-verify-build`.

## Review Focus

1. **Safety Margin is untouched.** For a fixture with a locked payoff, the value is identical before and after the change. Pinned in Task 1.
2. **The locked dip is the true low.** `lookahead_minimum` and `next_month_minimum` equal the dip balance, the date is the payoff day (the earliest day at that balance), and the note names the card. Pinned in Task 1.
3. **Weekly bar.** The week containing the dip reports the dip, with the note. Pinned in Task 1.
4. **No locked payoff in range.** All notes are None, and the figures equal the old ones. Pinned in Task 1.
5. **Hidden balances.** The note renders with no digits while values are masked. Pinned in Task 2.

---

### Task 1: Backend: the display walk stops masking and records the cause

**Files:**
- `backend/services/budget_snapshot.py`: `LookaheadWindow`, `_lookahead_window`, `_weekly_lows`, `_next_month_minimum` callers, and the snapshot assembly (~line 650-930).
- `backend/schemas.py`.
- `backend/services/calc_version.py`, `docs/architecture.md`.
- `backend/tests/test_snapshot_true_low.py`: new.

- [ ] **Step 1: Write the failing tests.** Build fixtures like the existing snapshot tests (see `backend/tests/test_snapshot_display_low_matches_forecast.py` and its `_freeze_today`). Each needs a checking account, an income item, and a card whose statemented payoff produces a projected `is_cc_locked` line that drops the balance below every other day before the next income.
  - `test_display_low_includes_locked_payoff`: `lookahead_minimum` and `lookahead_minimum_date` equal the dip day from `build_forecast`. `lookahead_minimum_note == "after the {name} statement payment"`.
  - `test_next_month_low_includes_locked_payoff`: the same check for `next_month_minimum`, `next_month_minimum_date` and `next_month_minimum_note` when the dip is next month.
  - `test_weekly_low_includes_locked_payoff`: the bucket containing the dip has `amount` equal to the dip and `note` set.
  - `test_safety_margin_unchanged`: compute the snapshot's Safety Margin fields with the fixture, and assert they equal the values from the Safety walk computed directly, i.e. `_lookahead_window(..., include_unbilled_card_bills=False)`. They must still mask.
  - `test_no_locked_payoff_no_note`: all three notes are None.
- [ ] **Step 2: Run and confirm failure.**
- [ ] **Step 3: Implement** per Architecture, then do the version bump and the doc bullet.
- [ ] **Step 4: Verify.** Run the full `cd backend && uv run --locked python -m pytest -q`, ruff, and the import check. Update only existing tests that pinned the masked DISPLAYED low, and list each with its reason. Never change a Safety Margin assertion.
- [ ] **Step 5: Prove the guard can fail.** Temporarily restore the mask on the display walk, confirm `test_display_low_includes_locked_payoff` fails, then restore.
- [ ] **Step 6: Commit** with the message `fix: Dashboard lowest points include a locked statement payment, like the Forecast`.

### Task 2: Frontend: show the cause note

**Files:**
- `frontend/src/lib/lowestBalanceRows.ts`: carry `note` on each row (`lookahead_minimum_note` and `next_month_minimum_note`; the merged row takes `next_month_minimum_note`).
- The component that renders those rows: find it via `lowestBalanceRows` imports.
- `frontend/src/components/dashboard/WeeklyLowsChart.tsx`: append ` · {note}` to the caption when the selected week has a note.
- `frontend/src/api` types, if typed.
- Tests next to the existing ones (`lowestBalanceRows` tests, `WeeklyLowsChart` tests).

- [ ] **Step 1: Write the failing tests.**
  - A row with a note renders `after the Chase Sapphire statement payment` after the date, in muted text.
  - The caption for a week with a note includes it.
  - Hidden balances: the markup contains the note and no digits from the amounts.
- [ ] **Step 2: Implement.**
- [ ] **Step 3: Verify.** Run `cd frontend && bun test && bunx vite build --outDir /tmp/ob-verify-build`.
- [ ] **Step 4: Commit** with the message `feat: Snapshot names the payment behind a low point`.
