# Recurring tab: category groups — design

Date: 2026-12-30 · Status: approved by Dan ("Go")

## Intent
Dan wants the Recurring tab's long bill lists easier to scan: fold items like subscriptions into one header that shows the monthly total, and expand it to see (and edit) the individual items. He chooses which categories become groups.

## Decisions
- **Group = a top-level budget category** (parent_id null, type expense). Items filed on its child categories roll up into it.
- **Dan picks** which top-level categories group, via a "Choose groups" checklist on the Recurring tab. Stored server-side as a new `categories.recurring_group BOOLEAN DEFAULT 0`, so it follows him across devices. Nothing checked by default → page looks unchanged until he picks.
- **Placement (my call, stated to Dan):** groups sit at the top of each existing list (Checking Expenses, Credit Card Charges), so a category can appear in both with its own subtotal. Un-grouped items keep today's due-day list (monthly first, then "Quarterly & yearly") under an "Everything else" divider (divider only shown when at least one group renders in that list).
- **Header:** chevron, category name, item count, `$X/mo`; collapsed by default; click/Enter/Space toggles (aria-expanded). Expanded body renders the same editable `ItemRow`s in due-day order.
- **Totals from the backend** (no client-side summing of money): `/recurring/breakdown` gains `list_groups`, using the same `monthly_equivalent` as `by_category` so they agree.
- The existing "By Category" card stays.

## Approaches considered
- Budget categories (chosen) — one source of truth, totals line up with Budget.
- Separate recurring-only labels — rejected: second labeling system to maintain.
- Grouping preference in localStorage — rejected: doesn't follow Dan across devices.

## Constraints
Active expense items only (income/card payments/inactive untouched). Owner-scoped. Masking in hidden-balances mode. Both themes, 400px. Never touches money calculations (display only).
