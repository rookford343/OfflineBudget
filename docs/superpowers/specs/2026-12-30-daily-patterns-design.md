# Daily tab: year view + big-spend patterns — design

Date: 2026-12-30 · Status: approved by Dan ("yes")

## Intent
Dan wants the Daily tab to tell him *when* he tends to spend big, and to see a whole calendar year at a glance.

## Decisions (Dan approved)
- **Big-spend day** = a day whose total is in the user's top 10% of daily totals (90th percentile of non-zero spend days) over the analysis window. Scales with his own habits.
- **Analysis window:** the last 12 months ending today (window = today − 365 days .. today), following the page's source filter and "Hide constant expenses" toggle. Independent of the month being viewed.
- **Analysis content** (below the calendar):
  - Weekday: for each weekday Sun..Sat, the count of big-spend days, share of all big-spend days, and average spend on that weekday (over all days in window, zeros included). Headline sentence naming the weekday with the most big-spend days and its share, e.g. "Saturdays are your biggest days — 31% of big-spend days."
  - Time of month: buckets 1–7, 8–14, 15–21, 22–end with big-spend counts and share; plus top 3 day-of-month numbers by big-spend count (ties broken by total).
  - Top 5 biggest days in the window (date, total, count) — clicking one navigates the calendar to that month and opens that day.
  - Fewer than 20 non-zero spend days in the window → show "Not enough history yet" instead of the analysis.
- **Year view:** a "Month | Year" switch above the calendar. Year shows 12 small month grids (Sun-first, reuse `calendarGrid`) shaded on ONE shared scale (max daily total of that year), year arrows (can't go past the current year), future days disabled. Clicking a day switches to Month view for that month with that day open.

## Constraints
Context only (never feeds forecast/budgets/emails; calc_guard allowlist entry). Money figures from the backend (frontend money guard). Masking in hidden-balances mode. Both themes with the readable palette in `frontend/src/lib/spendingChartTheme.ts`; fits 400px (year grids stack 2-up on phone, 3–4 up on desktop). Owner-scoped.

## Approach
New backend endpoint `GET /spending/daily-patterns?account_id&card_id&variable_only` built on `daily_totals` (services/spending_insights.py). Year view reuses `GET /spending/daily` with the year's range (≤366 days, already allowed). Alternatives rejected: computing patterns in the browser (violates money guard); a single-charge dollar threshold (Dan chose relative top 10%).
