# Safety Margin Follows the Card Cycle Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Safety Margin answers "how much can I still put on the cards this statement cycle", and stays put when the calendar month rolls over. Owner, 2026-11-30, picked approach A plus a window change ("Yes go"):
- Left to Spend and Spendable stay on the calendar month. Do not touch them.
- Safety Margin's low looks through the payment date of the statement you are spending into now, instead of stopping at the end of next calendar month.
- The hero shows the full Safety Margin with "until {card} closes {date} · N days · $X/day", instead of the "this week" proration that collapses on the last day of a month.

**Why (live, 2026-11-30):** Safety Margin read $7,504.56. The safety walk stops at Dec 31 (`_next_calendar_month_bounds`) and its low was Dec 31, right after a paycheck. The Dec 25 Chase payoff is locked and masked, which is correct. But charges made now on Chase close Dec 28 and are paid Jan 25, when checking projects $3,370.92, and that day sits outside the window.

**Architecture:**
- `backend/services/budget_snapshot.py` replaces `safety_window_end` (line ~731) with a cycle end from a new pure helper:
  - `_safety_cycle(active_cards, as_of) -> SafetyCycle | None`, where `SafetyCycle` is a NamedTuple `(card_name: str, close_date: date, payoff_date: date)`.
  - For each active card with a `statement_day` and `due_day`: close = `_next_occurrence_on_or_after(card.statement_day, as_of)`, payoff = `_card_payoff_date_for_charge(card, as_of)`. Both are in `forecast_engine.py`; import them.
  - The anchor is the card with the LATEST payoff date. Ties go to the EARLIEST close date, then the card name.
  - Window end = the anchor's `payoff_date`. With no qualifying card, return None and keep today's end-of-next-month window.
- The mask stays as is. A payoff whose statement has already closed is locked and excluded. The not-yet-closed cycle's payoff is unmasked and counts.
- New per-day figure: `safety_margin_per_day = safety_margin / safety_cycle_days`, quantized to 0.01. `safety_cycle_days = (close_date - as_of).days + 1`, inclusive of today, minimum 1. With no cycle, `safety_margin_per_day = safety_margin_today` and the cycle fields are None.
- `safety_margin_weekly` and `safety_margin_today` stay computed exactly as today. Scenario, installment and one-off previews, metric history and metric_diff still read them. Only the Dashboard hero and the email stop showing them.

**Tech Stack:** FastAPI + pytest (uv); React 19 + TS + bun:test.

**Spec:** the owner's choice above. Read `docs/architecture.md` first; it covers the money rules and the 2026-08-14 floor rule.

## Global Constraints

**Money**
- Bump `CALC_VERSION` 16→17 in `backend/services/calc_version.py`. The changelog entry, in the neighbors' style: `Safety Margin now looks through the payment date of the card statement you are spending into, not just the end of next month, and its per-day figure spreads over the days until that statement closes`.
- Add a matching bullet in `docs/architecture.md`, next to the Safety Margin window description.
- No change to Left to Spend, Spendable, `left_to_spend_weekly`, `spendable_today`, the display walk, `lookahead_minimum`, `next_month_minimum`, `weekly_lows` or the mask.
- `savings_pull_needed` keeps reading `safety_margin`, so it follows the new window. That is intended.

**Schema** (`backend/schemas.py`, the `BudgetSnapshot` model at ~2240, plus the frontend type)
- `safety_cycle_card: Optional[str] = None`
- `safety_cycle_close_date: Optional[date] = None`
- `safety_cycle_days: Optional[int] = None`
- `safety_margin_per_day: Decimal = Decimal("0")`

**Explain**
- Add `"safety_margin_per_day"`, built like `safety_margin_today`: start from "Safety Margin" (`safety_margin`), divided by `{N} days until {card} closes {Mon D}`.
- The Safety Margin explain's window text (line ~944) already prints its end date and must show the new end.

**Copy**
- Hero label `Safety Margin (this week)` becomes `Safety Margin`.
- The big figure is `safety_margin`, toned by `safetyMarginTone(safety_margin)`.
- Under it, replacing the `/day` and `this month` lines: `Until {card} closes {Mon D} · {N} days · {signed per-day}/day`. With no cycle: `{signed per-day}/day`.
- Under hidden balances, the amounts are masked. Card name, date and day count still show.
- The pending-charges and "Pull $X from savings" lines are unchanged.
- In the email, the hero figure is `safety_margin`, with the same "Until …" line. The text body's line becomes `Safety margin: {amount} (until {card} closes {Mon D}, {per-day}/day)`.

**Repo rules**
- uv and bun only. Never touch `.db` files. Use made-up amounts. Commit to `main` and do not push.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Run backend tests with `cd backend && uv run --locked python -m pytest …`.
- Build the frontend only with `bunx vite build --outDir /tmp/ob-verify-build`.

## Review Focus

1. **Locked payoff still excluded.** A card whose statement already closed has its upcoming payoff masked. The window reaches the NEXT cycle's payoff, and that dip counts. Pinned in Task 1.
2. **Month rollover.** On the last day of a month and on the 1st, `safety_margin` uses the same window end (when the anchor card's cycle has not changed), and the per-day figure does not collapse to the whole amount. Pinned in Task 1.
3. **Two cards.**
   - The anchor is the latest payoff, ties going to the earlier close.
   - A card that closes today is not chosen over one with a later payoff.
   - Pinned in Task 1, with Chase-like (close 28, due 25) and Apple-like (close 31, due 25) cards on 2026-11-30 and 2026-12-01.
4. **No cards / no statement_day.** The window falls back to the end of next month, the cycle fields are None, and nothing raises. Pinned in Task 1.
5. **Hidden balances.** The hero line shows the card, date and days, but no digits from the amounts. Pinned in Task 2.

---

### Task 1: Backend: the Safety Margin window ends at the cycle's payoff

**Files:**
- `backend/services/budget_snapshot.py`
- `backend/schemas.py`
- `backend/services/calc_version.py`
- `docs/architecture.md`
- New test file: `backend/tests/test_safety_margin_card_cycle.py`

- [ ] **Step 1: Write the failing tests.**
  - Unit tests of `_safety_cycle` with simple card objects (`SimpleNamespace` is fine), for focus items 3 and 4:
    - On 2026-11-30, Chase (28/25) plus Apple (31/25) gives `("Chase", 2026-12-28, 2027-01-25)`.
    - On 2026-12-01, both payoffs are 2027-01-25, and the tie goes to Chase (closes Dec 28).
    - No cards gives None.
  - Snapshot tests with a fixture in the style of `backend/tests/test_snapshot_true_low.py` (use `_freeze_today`): a checking account, income, and a card with a closed statement (`balance_due`, locked payoff) plus card spend that produces a bigger NEXT-cycle payoff after the end of next month.
    - `test_window_reaches_next_cycle_payoff`: `safety_margin` reflects the next-cycle dip, and the explain names the payoff date as the window end.
    - `test_locked_payoff_still_excluded`.
    - `test_per_day_spreads_to_close`: `safety_margin_per_day == safety_margin / days`, and the cycle fields are set.
    - `test_month_end_no_collapse`: on the last day of the month, `safety_margin_per_day != safety_margin` when the close is more than 1 day away.
    - `test_left_to_spend_unchanged`: equals the value computed with the old window. Compute it once before your change and pin it.
- [ ] **Step 2: Run and confirm failure.**
- [ ] **Step 3: Implement** per Architecture. Then do the version bump, the doc bullet and the explain entry.
- [ ] **Step 4: Verify.** Run the full `cd backend && uv run --locked python -m pytest -q`, `uv run --locked ruff check .` and `uv run --locked python -c "import backend.main, cli.budget"`. Update only existing tests that pinned the old end-of-next-month Safety window, and list each with its reason. Never change a Left to Spend assertion.
- [ ] **Step 5: Prove the guard can fail.** Temporarily restore `_next_calendar_month_bounds` as the end, confirm `test_window_reaches_next_cycle_payoff` fails, then restore.
- [ ] **Step 6: Commit** with the message `fix: Safety Margin looks through the current card cycle's payment`.

### Task 2: Dashboard hero and email show the cycle

**Files:**
- `frontend/src/components/dashboard/SnapshotHero.tsx` (lines ~32-84) and its tests.
- `frontend/src/api` snapshot type, if typed.
- `backend/services/summary_generator.py` (~575-583, 655-656, 803-804) and the email tests.

- [ ] **Step 1: Write the failing tests.**
  - The hero renders `Until Chase Sapphire closes Dec 28 · 29 days ·` and the per-day figure. The big figure shows `safety_margin`, and the label no longer contains "(this week)".
  - With no cycle, only the per-day line renders.
  - Hidden balances: no amount digits appear, and the card name and "29 days" do.
  - The email HTML and text contain the "until … closes" wording, and the margin figure equals `safety_margin`.
- [ ] **Step 2: Implement** per the Global Constraints copy. The tone is based on `safety_margin`.
- [ ] **Step 3: Verify.** Run `cd frontend && bun test && bunx vite build --outDir /tmp/ob-verify-build`, plus `cd backend && uv run --locked python -m pytest -q -k "email or summary"`.
- [ ] **Step 4: Commit** with the message `feat: Safety Margin shows the card cycle it covers`.
