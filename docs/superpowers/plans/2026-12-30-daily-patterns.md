# Daily Patterns Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Add big-spend pattern analysis and a full-year calendar view to the Spending → Daily tab.
**Architecture:** One new context-only backend endpoint for patterns; the year view reuses `/spending/daily`. Frontend extends `DailyTab.tsx` with two new components.
**Tech Stack:** FastAPI/SQLAlchemy (uv), React/TS/TanStack Query (bun).
**Spec:** `docs/superpowers/specs/2026-12-30-daily-patterns-design.md`

## Global Constraints
- Big-spend day = daily total ≥ the 90th percentile (nearest-rank on sorted non-zero daily totals) of non-zero spend days in the window; window = [today − 365 days, today]; honors account_id/card_id/variable_only.
- < 20 non-zero spend days in window → `enough_history: false` and the UI shows "Not enough history yet".
- Time-of-month buckets: "1–7", "8–14", "15–21", "22–end".
- Context only; add calc_guard allowlist entries with reason prefix "Spending insights context only". No client-side summing of displayed money (frontend money guard).
- Mask money in hidden-balances mode; colors from `frontend/src/lib/spendingChartTheme.ts`; both themes; fits 400px.
- Never touch data/budget.db or frontend/dist. Commit on main, no push, no real amounts in messages, end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Gates: `uv run --locked ruff check .`; `uv run --locked python -c "import backend.main, cli.budget"`; `cd backend && uv run --locked python -m pytest -q`; `cd frontend && bun run test`; `cd frontend && bunx vite build --outDir /private/tmp/claude-501/-Users-danford-Programming/fee227b1-d77f-4426-89c4-c98ff1a02245/scratchpad/dist-check --emptyOutDir`; `graphify update .`.

## Review Focus
1. All-zero / tiny history → no crash, `enough_history:false`.
2. Ties at the percentile threshold → all tied days count as big.
3. Feb / 31-day months in year view and the "22–end" bucket.
4. Weekday uses the calendar date (no UTC shift).
5. Refund-only (negative) days never count as big and don't break the percentile.

---

### Task 1: `/spending/daily-patterns` endpoint
**Files:** Modify `backend/services/spending_insights.py`, `backend/routers/spending.py`, `backend/schemas.py`, `backend/tests/test_calc_guard.py`. Test: `backend/tests/test_spending_daily_patterns.py`.
**Interfaces — Produces:** `GET /spending/daily-patterns?account_id&card_id&variable_only` →
`DailyPatterns{enough_history: bool, window_start: date, window_end: date, threshold: Decimal|None, big_day_count: int, weekdays: list[WeekdayStat{weekday: int (0=Sun..6=Sat), name: str, big_days: int, share: float, avg_spend: Decimal}], month_parts: list[MonthPartStat{label: str, big_days: int, share: float}], top_dates_of_month: list[int] (≤3), top_days: list[DailySpendEntry] (≤5, by total desc)}`. Built from `daily_totals(...)` (reuse; window from router `_today()` seam).
- [ ] Failing tests (frozen today): `test_patterns_threshold_top_10pct`, `test_patterns_ties_at_threshold_all_count`, `test_patterns_weekday_counts_and_share` (Saturday-heavy fixture → weekday 6 has the most, share computed), `test_patterns_month_parts_and_top_dates`, `test_patterns_top_days_sorted_max5`, `test_patterns_not_enough_history` (<20 spend days → enough_history false, lists empty), `test_patterns_refund_days_never_big`, `test_patterns_variable_only_respected`.
- [ ] Run → FAIL. Implement. Run full suite → PASS. Commit `feat(spending): daily big-spend patterns endpoint`.

### Task 2: Year view + analysis UI
**Files:** Create `frontend/src/pages/spending/YearCalendar.tsx`, `frontend/src/pages/spending/DailyPatterns.tsx`; modify `frontend/src/pages/spending/DailyTab.tsx`, `frontend/src/api/index.ts` (`spendingApi.dailyPatterns(accountId?, cardId?, variableOnly?)`). Pure helpers + bun tests in `frontend/src/lib/calendarGrid.ts` / `.test.ts` as needed (e.g. `yearMonths(year)`, `patternHeadline(weekdays)`).
**Interfaces — Consumes:** Task 1 endpoint; existing `spendingApi.daily`, `calendarGrid`, `shade`, `spendingChartTheme`.
- [ ] Failing bun tests for any new pure helper (e.g. `patternHeadline` → "Saturdays are your biggest days — 31% of big-spend days"; returns null when no big days).
- [ ] Implement: Month|Year segmented switch (keyboard accessible, aria-pressed); Year view per spec (one `/daily` call for Jan 1..min(Dec 31, today)); clicking a day → month view with day open. Analysis section below the calendar in both views: headline, weekday bars (Recharts or simple bars), month-part bars, top dates, top 5 days (click → navigate). "Not enough history yet" state.
- [ ] Gates pass. Commit `feat(spending): daily year view and big-spend patterns`. Update `docs/USER_GUIDE.md` Daily section in the same commit.
