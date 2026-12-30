# Spending Insights Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a "Hide constant expenses" toggle plus a month pace line, What-changed cards, category/merchant detail panels and a Daily calendar tab to the Spending page.

**Architecture:** One backend predicate decides whether a spend row is "constant". The router's `_spend_rows` and `merchant_totals` apply it when `variable_only=True`, so every endpoint agrees. New read-only endpoints (`/daily`, `/insights`, `/category-history`, `/merchant-history`) live in a new service module and are context only. The frontend adds new components under `frontend/src/pages/spending/`, with the pure math in `frontend/src/lib/` tested with bun.

**Tech Stack:** FastAPI + SQLAlchemy (uv), React + TypeScript + Recharts + TanStack Query (bun).

**Spec:** `docs/superpowers/specs/2026-12-30-spending-insights-design.md`

## Global Constraints

- Context only. Nothing may change forecast, Safety Margin, Left to Spend, budgets, digests or emails. `classified_rows` in `backend/services/real_spend.py` is NOT modified.
- `variable_only` defaults to `False` everywhere. With it False, every existing endpoint's output is byte-identical to today's.
- Constant rule: a spend row is constant iff it is NOT linked to a Recurring item with `amount_varies == True`, AND (its own category has `is_discretionary == False`, OR `recurring_item_id IS NOT NULL`). Uncategorized rows with no recurring link are variable. (Ruling: this uses the category's *own* flag, the same rule `spending_by_category` uses for `discretionary_actual` at `backend/routers/spending.py:342`. The spec's "or its top-level parent" wording is superseded so the two never disagree.)
- All endpoints are owner-scoped. A foreign `category_id` returns 404.
- Running hot / cooling off thresholds: `HOT_MIN_DOLLARS = 25`, `HOT_MIN_PCT = 0.20`, average over up to 6 prior full months, skip the category if it has < 3 full months. Current month is prorated by `day_of_month / days_in_month`; past months are not prorated. Up to 2 hot, up to 1 cooling, up to 3 new merchants.
- New merchant = a display name (via `build_alias_map` / `display_name`) with a spend charge in the viewed month and none in the 12 months before the 1st of the viewed month, with the same filters.
- Frontend money text goes through the existing hidden-balance mask (`maskIfHidden` / `maskMoneyText`). Both light and dark themes must work. Everything must fit 400px wide.
- Toggle default on, persisted in localStorage key `spending.hideConstant` (wrapped in try/catch).
- Never touch `data/budget.db` or `frontend/dist`. Tests use the isolated temp DB from `backend/tests/conftest.py`. Commit on main, never push or deploy. Commit messages contain no real amounts. End commits with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Gates per task: `uv run --locked ruff check .`, then `uv run --locked python -c "import backend.main, cli.budget"`, then backend tests `cd backend && uv run --locked python -m pytest -q`, then `cd frontend && bun run test`. Frontend tasks also run `bunx vite build --outDir /private/tmp/claude-501/-Users-danford-Programming/fee227b1-d77f-4426-89c4-c98ff1a02245/scratchpad/dist-check --emptyOutDir`. Finish with `graphify update .`.

## Review Focus

1. A month with zero spend days, or a 31-day month compared against 30- or 28-day months: the pace line and calendar must not crash or misalign. Task 2 tests the `/daily` zero-fill, and Task 4 tests `pacePoints` for Feb vs Jan.
2. Day 1 of a month: the pace projection divides by day-of-month. With no spend yet, it must show "No spending yet" rather than NaN. Tested in Task 4.
3. Refund-only merchant or category (a net negative month) in history or insights must not 500, and must not count as "new". Tested in Tasks 2 and 3.
4. A Recurring item marked "amount varies" in a fixed category must stay visible with the toggle on. Tested in Task 1.
5. Toggle off must give exactly today's numbers. Task 1 has a parity test.

---

### Task 1: Constant-expense filter + `variable_only` on existing endpoints

**Files:**
- Create: `backend/services/spending_variable.py`
- Modify: `backend/routers/spending.py` (`_spend_rows`, `spending_monthly`, `spending_line_items`, `spending_monthly_by_category`, `spending_by_category`, `spending_by_merchant`)
- Modify: `backend/services/spending_helpers.py` (`merchant_totals` gets `variable_only: bool = False`)
- Test: `backend/tests/test_spending_variable_only.py`

**Interfaces:**
- Produces: `constant_predicate(db: Session, user_id: int) -> Callable[[ClassifiedRow], bool]`. It does one query to collect the user's recurring item ids with `amount_varies=True`, then returns a closure that is True when the row is constant.
- Produces: `_spend_rows(db, user_id, start, end, *, variable_only: bool = False, **filters)`.
- Produces: query param `variable_only: bool = False` on `/spending/monthly`, `/transactions`, `/monthly-by-category`, `/by-category`, `/by-merchant`.

- [ ] **Step 1: Write failing tests**, building fixtures with the patterns in `test_spending_source_filter.py`:
  - `test_fixed_category_row_hidden`: a mortgage row in an `is_discretionary=False` category is excluded from `/spending/monthly?variable_only=true` and included without the flag.
  - `test_recurring_linked_row_in_discretionary_category_hidden`: a card row linked to a non-varying recurring item, in a discretionary category, is excluded.
  - `test_amount_varies_bill_stays_visible`: a checking row linked to a recurring item with `amount_varies=True`, in a fixed category, is included with `variable_only=true`.
  - `test_uncategorized_unlinked_visible`.
  - `test_flag_off_parity`: for the same fixture, every one of the five endpoints returns identical JSON with no flag and with `variable_only=false`.
  - `test_by_merchant_variable_only` and `test_by_category_variable_only`: both totals drop the hidden rows.
- [ ] **Step 2:** Run `cd backend && uv run --locked python -m pytest tests/test_spending_variable_only.py -q`. Expect FAIL, because the param is unknown and the totals are unchanged.
- [ ] **Step 3:** Implement `constant_predicate`, thread `variable_only` through as listed, and add it to `merchant_totals`.
- [ ] **Step 4:** Run the new tests, then the full backend suite. Expect PASS.
- [ ] **Step 5:** Commit `feat(spending): variable_only filter hides constant expenses`.

### Task 2: `/spending/daily` and `/spending/insights`

**Files:**
- Create: `backend/services/spending_insights.py`
- Modify: `backend/routers/spending.py`, `backend/schemas.py`
- Modify: `backend/tests/test_calc_guard.py` (add one allowlist entry per new summing function, same style as the `services/amazon/summary.py:_coverage` entry)
- Test: `backend/tests/test_spending_insights.py`

**Interfaces:**
- Consumes: `_spend_rows(..., variable_only=)` and `merchant_totals(..., variable_only=)` from Task 1. Move `_spend_rows` into the service module (or import it) so the router and the service share it. No duplicate copy.
- Produces: `GET /spending/daily?start&end&account_id&card_id&variable_only` returns `list[DailySpendEntry{date: date, total: Decimal, count: int}]`, with every day in [start, end] present (zero-filled) and `count` counting charges only. 400 if `end < start` or the range is over 366 days.
- Produces: `GET /spending/insights?year&month&account_id&card_id&variable_only` returns `SpendingInsights{hot: list[CategoryMove], cooling: list[CategoryMove], new_merchants: list[MerchantSpendingEntry], largest: SpendingLineItem | None}`, where `CategoryMove{category_id: int, category_name: str, color: str | None, actual: Decimal, average: Decimal, delta: Decimal, pct: float}`. `average` is the prorated average when the month is the current month.

- [ ] **Step 1: Write failing tests:**
  - `test_daily_zero_fills_range`: 3 days, spend on day 2 only, gives 3 rows `[0, x, 0]`.
  - `test_daily_rejects_bad_range`: returns 400.
  - `test_daily_refund_nets`.
  - `test_insights_hot_prorated`: frozen "today" = 15th of a 30-day month. The category averaged 600 over 6 prior months and has 450 MTD, so prorated avg 300, delta 150, pct 0.5, and it is listed as hot. Freeze today the way existing tests do (grep `freeze` / `monkeypatch` for `date.today` in `backend/tests`).
  - `test_insights_thresholds`: a $20 delta, or a 10% rise, is not hot.
  - `test_insights_skips_short_history`: a category with only 2 prior full months does not appear.
  - `test_insights_new_merchant`: seen in month only means new. Seen 11 months earlier means not new. Refund-only in month means not new.
  - `test_insights_largest_charge`.
  - `test_insights_variable_only_respected`.
- [ ] **Step 2:** Run them and expect FAIL.
- [ ] **Step 3:** Implement the schemas, the service functions `daily_totals(...)` and `month_insights(...)`, and the routes. Add the calc_guard entries with a reason string that starts "Spending insights context only".
- [ ] **Step 4:** Run the tests, the full suite and `test_calc_guard.py`. Expect PASS.
- [ ] **Step 5:** Commit `feat(spending): daily totals and month insights endpoints`.

### Task 3: Category and merchant history endpoints

**Files:**
- Modify: `backend/services/spending_insights.py`, `backend/routers/spending.py`, `backend/schemas.py`, `backend/tests/test_calc_guard.py`
- Test: `backend/tests/test_spending_history.py`, plus one test in `backend/tests/test_security_regressions.py`

**Interfaces:**
- Produces: `GET /spending/category-history?category_id&months=12&account_id&card_id&variable_only` returns `SpendingHistory{name: str, months: list[{month: "YYYY-MM", total: Decimal}], average: Decimal | None, top: list[MerchantSpendingEntry]}`.
  - The months run from the current month back 11 months, oldest first, zero-filled.
  - `average` covers full months only (the current month excluded) and is None if there are none.
  - `top` is the top 5 merchants over the 12 months for that category (via `merchant_totals(category_ids=[id] + child ids if it is a parent)`).
  - `months` is clamped to 1..24.
- Produces: `GET /spending/merchant-history?name&months=12&...same filters` returns the same shape, matched on `display_name`. `top` is replaced by the last 10 charges as `SpendingLineItem` in field `recent`, so the schema is `SpendingHistory{..., top: list | None, recent: list | None}`.

- [ ] **Step 1: Write failing tests:**
  - `test_category_history_shape_and_average`
  - `test_category_history_parent_includes_children`
  - `test_merchant_history_matches_alias_display_name`
  - `test_history_refund_only_month_no_500`
  - `test_history_months_clamped`
  - In `test_security_regressions.py`: `test_category_history_foreign_category_404`. The docstring line gets the same text.
- [ ] **Step 2:** Run them and expect FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the full suite and expect PASS.
- [ ] **Step 5:** Commit `feat(spending): category and merchant history endpoints`.

### Task 4: Toggle, What-changed cards and pace line (frontend)

**Files:**
- Create: `frontend/src/lib/spendingPace.ts`, `frontend/src/lib/spendingPace.test.ts`
- Create: `frontend/src/pages/spending/WhatChanged.tsx`, `frontend/src/pages/spending/PaceLine.tsx`
- Modify: `frontend/src/api/index.ts` (`spendingApi.daily`, `spendingApi.insights`, plus the `variableOnly?: boolean` arg on `monthly`, `monthlyByCategory`, `byCategory`, `byMerchant`, `lineItems`)
- Modify: `frontend/src/pages/Spending.tsx`

**Interfaces:**
- Consumes: the Task 1 and Task 2 endpoints.
- Produces, in `spendingPace.ts`:
  - `cumulative(days: {date: string; total: number}[]): number[]` returns a running sum per day index.
  - `pacePoints(cur: DailyRow[], prev: DailyRow[], todayDay: number): {day: number; current?: number; previous?: number}[]` has one entry per day 1..max(len cur month, len prev month). `current` stops at `todayDay`, and `previous` stops at the prev month's length.
  - `projection(spentSoFar: number, todayDay: number, daysInMonth: number, prevTotal: number): {projected: number; diff: number; label: string} | null` returns null when `spentSoFar === 0`. Copy: `"On pace for $X less than <Mon>"` or `"On pace for $X more than <Mon>"` (the amount is formatted with `fmt` and masked by the caller).
- Produces: the `hideConstant` state in `Spending.tsx`, passed as `variableOnly` to every overview query except the unfiltered call that the hero and stat cards use.

- [ ] **Step 1: Write failing bun tests**:
  - `cumulative` of `[5,0,10]` is `[5,5,15]`.
  - `pacePoints` with a Feb (28 days) current and a Jan (31 days) prev, `todayDay` 10, gives 31 entries. `current` is undefined after day 10, and `previous` is defined through day 31.
  - `projection(0, 1, 31, 500)` is null.
  - `projection(300, 10, 30, 1000)` has projected 900, diff -100, and a label containing "less".
- [ ] **Step 2:** Run `cd frontend && bun test src/lib/spendingPace.test.ts` and expect FAIL.
- [ ] **Step 3:** Implement the helpers.
- [ ] **Step 4:** Wire the UI.
  - **Header toggle:** a labelled switch reading "Hide constant expenses". The subtitle prefix becomes "Variable spending ·" when on.
  - **Overview order:**
    1. `<WhatChanged>`
    2. `<PaceLine>`
    3. The hero and stat cards (unfiltered `/by-category`)
    4. The existing charts and lists (filtered)
  - **WhatChanged:** cards per the mockup (Running hot, Cooling off, New merchant, Largest charge), all using the page's source filter and toggle, always for the current month. If every list is empty, it shows nothing.
  - **PaceLine:** a Recharts `LineChart`. Current month is solid in the accent color. Previous month is dotted. It has a pill with the projection. It always shows the current month vs the previous month, using `/daily` twice.
  - **Category list:** when the toggle is on and a row has a budget, show "excludes constant" in place of the over/under color.
- [ ] **Step 5:** Run the bun tests, vite build and the backend suite. Expect PASS.
- [ ] **Step 6:** Commit `feat(spending): hide-constant toggle, what-changed cards, pace line`.

### Task 5: Detail panel (frontend)

**Files:**
- Create: `frontend/src/pages/spending/HistoryPanel.tsx`
- Modify: `frontend/src/api/index.ts` (`spendingApi.categoryHistory`, `spendingApi.merchantHistory`), `frontend/src/pages/Spending.tsx`

**Interfaces:**
- Consumes: the Task 3 endpoints, plus `hideConstant` and the source filter from Task 4.
- Produces: `<HistoryPanel target={{kind:"category", id, name} | {kind:"merchant", name}} onClose />`.

- [ ] **Step 1:** Add a pure helper `vsAveragePct(current: number, average: number | null): number | null` to `frontend/src/lib/spendingPace.ts`. It returns null when the average is null or 0. Write the failing bun tests first: `vsAveragePct(846, 612)` rounds to 38, and `vsAveragePct(5, null)` is null. Then implement it.
- [ ] **Step 2:** Build the panel.
  - Contents:
    - 12 bars with the current month highlighted.
    - A dashed average `ReferenceLine` labelled "avg $X".
    - A pill reading "+N% vs avg" (red when above, green when below).
    - Top merchants (category) or recent charges (merchant).
    - A close ✕ button.
  - It opens from a category list row, a category chip (with a long-press or a separate "details" icon, so the chip's existing filter click keeps working), a Top Merchants row, and a Merchants-tab row (a name click; the rename pencil is unchanged).
  - The existing bar-segment drill stays as it is.
  - Uncategorized and "(uncategorized)" synthetic rows are not clickable.
- [ ] **Step 3:** Run the bun tests and vite build. Expect PASS.
- [ ] **Step 4:** Commit `feat(spending): category and merchant history panel`.

### Task 6: Daily tab + docs (frontend)

**Files:**
- Create: `frontend/src/pages/spending/DailyTab.tsx`, `frontend/src/lib/calendarGrid.ts`, `frontend/src/lib/calendarGrid.test.ts`
- Modify: `frontend/src/pages/Spending.tsx` (add `"daily"` to the `activeTab` union and the tab array between "trends" and "merchants", and update the help text)
- Modify: `docs/USER_GUIDE.md` (Spending section: the toggle, what "constant" means, how to link a subscription to a Recurring item so it hides, the pace line, What changed, detail panels, the Daily tab), `docs/architecture.md` (a one-paragraph note that these endpoints are context only and that `variable_only` never touches `classified_rows`)

**Interfaces:**
- Produces: `calendarGrid(year: number, month: number): (number | null)[]` returns leading nulls for the weekday offset (Sunday first), then 1..daysInMonth, padded with nulls to a multiple of 7.
- Produces: `shade(total: number, max: number): number` returns a 0..1 intensity, with 0 when max is 0.

- [ ] **Step 1: Write failing bun tests**:
  - `calendarGrid(2026, 2)` (Feb 2026 starts on a Sunday) has length 28 and its first element is 1.
  - `calendarGrid(2026, 12)` (Dec 1 2026 is a Tuesday) has 2 leading nulls and a length divisible by 7.
  - `shade(0, 0)` is 0, and `shade(50, 100)` is 0.5.
- [ ] **Step 2:** Implement the helpers. Then build the tab:
  - A month picker that defaults to the current month.
  - Month total and daily average.
  - Weekday headers.
  - Cells shaded with the accent color mixed by `shade`, and the masked amount in the title/aria-label.
  - Clicking a day lists that day's lines via `lineItems(day, day, ..., variableOnly)`.
  - It respects the source filter and the toggle, and fits 400px.
- [ ] **Step 3:** Write the docs.
- [ ] **Step 4:** Run the bun tests, vite build and the full backend suite. Expect PASS. Then run `graphify update .`.
- [ ] **Step 5:** Commit `feat(spending): daily spending calendar tab + docs`.
