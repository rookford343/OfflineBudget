# Spending tab insights — design

Date: 2026-12-30 · Status: approved in conversation, pending doc review

## Intent

Dan finds the Spending tab "just OK". He reviewed six patterns from other apps (mockups at
claude.ai artifact "Spending tab ideas") and picked four:

1. **Month pace line** (Copilot): cumulative spend so far this month vs last month on the same days.
2. **Category & merchant detail** (Monarch): click a category/merchant → 12-month bars + average + top merchants.
3. **What changed this month** (Lunch Money / Simplifi): call-out cards at the top of Overview.
4. **Daily spending calendar**: month grid shaded by daily spend; click a day → its purchases.

The why, in Dan's words: "I want to see things that change over time to help inform better
spending." Constant expenses (mortgage, subscriptions) must be optionally kept out, because they
don't change and they drown out the spending he can act on.

## Goals

- A page-level **"Hide constant expenses"** toggle, **on by default**, that every new view and the
  existing Overview charts respect.
- The four views above, using the exact same spending rules the tab uses today (no transfers, no
  card payoffs, refunds net), and honoring the source filter (All / one account / one card).

## Non-goals / anti-goals

- Context only. Must never change forecast, Safety Margin, Left to Spend, budgets, or emails
  (add new endpoints to the calc_guard context-only allowlist the same way Amazon summary is).
- No treemap, no category pace colors (options 2 and 5 were not picked).
- No new money calculation semantics: totals for a range with the toggle off must equal what
  `/spending/monthly` and `/spending/by-category` report for that range today.
- Never print real balances/amounts in commits (repo is public).

## What counts as a "constant expense"

A spending line is constant when it is **not** linked to a Recurring item whose
`amount_varies == True`, **and either**:
- its category (or its top-level parent) is a **fixed** category (`is_discretionary == False`), or
- it is linked to a Recurring item (`recurring_item_id IS NOT NULL` on `Transaction` or
  `CreditCardTransaction`). This catches subscriptions filed under discretionary categories.

Dan's decision (2026-12-30): bills that vary month to month (Recurring items marked "amount
varies": electric, water, gas) always stay visible, even inside a fixed category, because they
change over time and are worth watching.

Uncategorized lines are treated as variable. Known gap, stated in the UI help: a subscription that
is neither in a fixed category nor linked to a Recurring item still shows; linking it fixes that.

## Design

### Backend (one service module + endpoints under `/spending`)
- `variable_only: bool = False` query param added to the endpoints the Overview uses
  (`/spending/monthly`, `/spending/monthly-by-category`, `/spending/by-merchant`,
  `/spending/transactions`), filtering lines by the rule above. Default False keeps every existing
  caller (emails, digests, dashboard) unchanged.
- `GET /spending/daily?start&end&account_id&card_id&variable_only` → `[{date, total, count}]`, one
  row per day in range including zero days. Feeds the pace line and the calendar.
- `GET /spending/insights?year&month&account_id&card_id&variable_only` → what-changed cards:
  - **Running hot**: up to 2 categories whose month-to-date spend, compared against their average
    over the previous 6 full months **prorated to the same day of month** for the current month,
    is highest above average (min $25 and 20% above).
  - **Cooling off**: up to 1 category furthest below its prorated average (same thresholds).
  - **New merchants**: merchants (using the existing merchant alias/grouping) with a charge this
    month and none in the prior 12 months; up to 3, largest first.
  - **Largest charge**: the single biggest spending line this month (date, merchant, source).
  - Past months use the full month, not proration.
- `GET /spending/category-history?category_id&months=12&...filters` and
  `GET /spending/merchant-history?name&months=12&...filters` → monthly totals + average of full
  months (current partial month excluded from the average, matching existing `monthly_average`) +
  top merchants (category) or recent charges (merchant).
- All owner-scoped; a foreign category id returns 404 (security regression test).

### Frontend (Spending page)
- Toggle in the header next to the source select: "Hide constant expenses" (persisted per browser
  in localStorage, default on). Subtitle reads e.g. "Variable spending · checking + all cards".
- **Overview order**: What changed cards → Pace line → Discretionary hero + stat cards (unchanged,
  these keep their own discretionary/fixed framing) → Monthly bars → Category chart → Top merchants
  → Category list.
- **Pace line**: current month cumulative (solid) vs previous month cumulative on the same day
  numbers (dotted, full month drawn faintly so the trajectory is visible). Header shows spent so far
  and a pill: "On pace for $X less/more than <prev month>" using
  `projected = spent_so_far / today_day * days_in_month` vs prev month total. Always the current
  month regardless of the page date range; follows the source filter and the toggle. Days 31 vs 30
  align by day number; missing days in a shorter month stop the line.
- **Detail panel**: opens from a category list row, a category chip, a Top Merchants row, or a
  Merchants-tab row. Shows 12 monthly bars, dashed average line, current month highlighted, pill
  "+N% vs avg", then top merchants (category) or recent charges (merchant). Replaces the existing
  category × month drill panel only when opened from a row/chip; existing bar-segment drill-down
  stays.
- **Daily tab** (new, between Trends and Merchants): month picker (defaults current month),
  7-column calendar shaded by that day's total relative to the month's max (accent color mix),
  amounts shown on hover/title and under the day number on wide screens; weekday headers; month
  total and daily average above. Click a day → list of that day's lines via
  `/spending/transactions` with start=end=that day.
- Money text uses the existing mask helper (hidden-balance mode). Both themes. Mobile: calendar
  fits 400px; cards stack.

## Approaches considered

- **Filter in the frontend** using category flags: can't see `recurring_item_id`, and would
  duplicate money rules client-side. Rejected.
- **Separate "Insights" tab** holding all four: lower risk to Overview, but Dan wants the change
  visible where he already looks. Rejected; only the calendar gets a tab because it's a full-width
  month view.
- **Chosen**: backend `variable_only` filter shared by all endpoints + new read-only endpoints, UI
  in Overview plus a Daily tab.

## Builder-check rulings (Iris's calls, 2026-12-30)

- **Where the filter lives:** `variable_only` is applied once inside the shared row source
  (`classified_rows` / `_spend_rows` in `spending_helpers.py`), not per endpoint, so every endpoint
  that takes the flag agrees. `/spending/by-category` also takes `variable_only`; the category chart
  and category list send it, while the Discretionary hero and the three stat cards keep using an
  unfiltered `/by-category` call (they already frame fixed vs discretionary themselves).
- **Per line, not per category:** a category can be partly hidden (e.g. a subscription inside
  Entertainment). Budgets shown next to a filtered category total get an "excludes constant" hint
  instead of a misleading over/under color.
- **Categories for insights and detail:** leaf budget categories (same rows as the category list);
  a parent with no children counts as its own leaf. Averages use the full months available up to 6;
  fewer than 3 full months of history → the category is skipped for Running hot / Cooling off.
  Uncategorized is not clickable.
- **New merchants:** grouped by the existing alias/display name across checking and cards (a
  merchant seen on either source before counts as seen). "Prior 12 months" = the 12 months before
  the 1st of the viewed month, with the same filters as the cards.
- **Card timing:** no lag flag. The views use exactly what `classified_rows` counts as spend today.
- **merchant-history** is keyed by the display name the UI shows.
- **calc_guard:** follow whatever entry style `test_calc_guard.py` uses for the Amazon summary.

## Left to the builder

Component file split (new files under `frontend/src/pages/spending/`), exact pill copy, chart
styling within the existing chart theme (`chartTheme()`), threshold constants as named module
constants.
