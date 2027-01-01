# Architecture: where every number comes from

Read this before touching any money calculation. It is the map from a figure on a
screen or in an email to the function that computes it, and the checklist for
consolidating those functions into one shared layer.

Design background: `docs/superpowers/specs/2026-11-06-calculation-consistency-design.md`.
Status: every money figure is computed in `backend/services` (calculation version 12), and the
frontend displays them. `frontend/tests/moneyGuard.test.ts` fails if browser code starts adding or
subtracting money again. Each row's "function" column is where the figure is computed.

## System overview

```
bank sync (SimpleFIN / Plaid / CSV / OFX)
        |
        v
SQLite database  (accounts, transactions, card transactions, recurring items,
        |          planned expenses, overrides, pending charges)
        v
shared calculation layer   backend/services/*
   month model . card payment model . real-spending rule . pending + thresholds
   forecast walk (forecast_engine.build_forecast)
        |
        v
API routers   backend/routers/*
        |
        v
screens (frontend/src/pages/*)  and  emails (summary_generator.py)
```

Rule of the layer: one recipe per base quantity, computed in one place, read by every
screen, email and endpoint.

## Number provenance table

Paths are under `backend/` unless noted. Names are functions unless noted.
"Surfaces" lists where the figure shows up.

| Figure | Plain-English definition | Function (file) | Surfaces |
|---|---|---|---|
| Month income / bills / one-offs | Every income and bill occurrence in a calendar month, with override amounts, Social Security boost, `include_in_forecast` filter, planned one-offs | `build_month_base` (services/month_base.py) | Recurring strip, Leftover, card bill split |
| Card-linked bills this month | Recurring bills charged to a card rather than checking | `card_bill_occurrences` (services/month_base.py) | Leftover, Left to Spend, Safety Margin |
| Leftover | Income minus bills minus planned one-offs plus planned inflows minus committed savings and the Groceries budget for the month: `MonthBase.left_over` | `build_month_base` (services/month_base.py); `leftover_parts` (services/budget_snapshot.py) only reads it | Dashboard Household Snapshot, daily email, Recurring strip |
| Recurring "Left over" | The same `MonthBase.left_over`, with its explain panel | `build_month_summary` (services/month_summary.py) over `build_month_base` | Recurring page strip |
| Left to Spend | Leftover minus card spending this month and pending charges, plus card bills already counted, plus card one-offs | `compute_budget_snapshot` (services/budget_snapshot.py) over `card_month_spending`, `transaction_fed_card_ids`, `balance_based_card_spend` (services/card_spending.py) | Dashboard, daily email, /spending/snapshot |
| Weekly / today allowance | Left to Spend or Safety Margin spread over weeks or days left | `_weekly_allowance`, `compute_budget_snapshot` (services/budget_snapshot.py) | Dashboard, email |
| Safety Margin | Lowest floor-candidate balance (`floor_balances`: a locked card payment added back from its payoff through the next income day; every other line counts) from today through the payoff of the open card cycle, else end of next month (walk without unbilled card bills) minus unbilled card bills plus bills charged so far | `_lookahead_window`, `_floor_minimum`, `compute_budget_snapshot` (services/budget_snapshot.py), `floor_balances` (services/forecast_walk.py) | Dashboard, email |
| Displayed lowest point (3-month low) | Lowest forecast balance over the lookahead window, walk including unbilled card bills, including locked statement-payoff dips (labelled with the card) | `_lookahead_window`, `_lookahead_minimum` (services/budget_snapshot.py), `floor_mask` (services/forecast_walk.py, names the dip for the cause note) | Dashboard, email |
| Next-month minimum | Lowest forecast balance in the next calendar month | `_next_month_minimum`, `_next_calendar_month_bounds` (services/budget_snapshot.py) | Dashboard, email |
| Risk banner (first breach, amount, status) | First day below the cushion and the window's lowest balance over the standard walk, read off the same floor candidates as Safety Margin (`floor_balances` computed over the full walk, then cut to today onward: a locked payment is added back inside its dip, nothing else is hidden; the reported amount is that candidate balance). An actual overdraft is never skipped: if only a locked payoff day goes below $0, status is red (`danger`) with that first negative day. The Checking level rule's top-ups and sweeps are never in these walks (v23: `build_forecast` leaves them out unless `apply_buffer_transfers=True`, which only the Forecast tab's `include_auto_transfers` preview passes), so the transfer signal is normally empty; with an active rule the suggested top-up is the first non-zero top-up of the rule's schedule (`suggest_rule_transfer`, offered even when not at risk). That schedule (`_compute_transfer_schedules`) is anchored at today, never an earlier date: a dry run from today (no buffer transfers, accepted planned transfers counted, running total 0) with check points today (covering today up to the day before the next check day) and then every later check day; each point whose lowest balance in its stretch is under the action threshold gets whole increments up to the target floor, dated at the point, nothing before today. The Forecast preview uses the same schedule (past dates get no rule transfers), so banner and preview agree across a year boundary, a checkpoint on today (typed or the daily sync's) moves the first check point to tomorrow because the checkpoint would overwrite a transfer dated today (the fallback `suggest_transfer` date follows the same rule), and a dip later this month after the check day is covered today. It moves on once a top-up is accepted, otherwise it is sized from the unmasked window minimum | `walk_risk`, `floor_entries`, `floor_balances` (services/forecast_walk.py), `find_balance_risk`, `risk_status` (services/forecast_engine.py); `/forecast/risk` (routers/forecast.py), `generate_weekly_digest` (services/summary_generator.py) | Risk banner, weekly digest |
| Cushion status (amber/red) | Amber below the cushion, red below $0 | `cushion_status` (services/cushion.py); `lookahead_status` and `risk_status` call it | Dashboard, risk banner, email |
| Cushion | `user.safety_cushion` (default $1,000), the one cushion for the 3-month low, the risk banner and the Wish List | `cushion_for` (services/cushion.py); read by `compute_budget_snapshot`, `effective_cushion` (services/wish_plan.py), `/risk` (routers/forecast.py), the weekly digest | Dashboard, Wish List, risk banner, email |
| Forecast balances | Day-by-day projected checking balance | `build_forecast` (services/forecast_engine.py) | Forecast tab, lows, risk banner, Wish List, upcoming bills, baselines |
| Forecast walk start/flags | The standard walk: starts 45 days before today; purpose `display` (unbilled card bills in) or `safety` (out). Every start gives the same balances from that horizon on | `standard_walk` (services/forecast_walk.py), horizon and bridges in `build_forecast` (services/forecast_engine.py). Custom ranges, with a comment: GET /forecast, /multi-year, /monthly-summary (routers/forecast.py), `build_quarters` | Forecast tab, lows, risk banner, digest, upcoming bills, Wish List, baselines |
| Card payment amount (payoff) | Locked statement payoff, cycle estimate (pending + spent since statement + subscriptions before close + one-offs), second-hop rule, flat estimate, subscription fallback; basis kept on `ForecastTransaction.basis` | `card_payments`, `card_payment_plan` (services/card_payment_model.py); helpers `_card_payoff_date_for_charge`, `_card_subscription_charges`, `_cc_actual_nearby` (services/forecast_engine.py) | Forecast tab, Safety Margin, explain notes (`_cc_basis_note`) |
| Pending charges (fresh) | Hand-typed or synced pending total, ignored when older than 7 days | `card_pending` (services/pending.py), read by the forecast, Left to Spend, available-to-spend, the email and statement checks. The frontend shows the already-resolved `pending_effective` (on `CreditCardOut`) and the snapshot's `pending_cards_count` / `pending_cards_total` (active cards with fresh non-zero pending, from `compute_budget_snapshot`); it reads the raw field only to pre-fill the edit box | Forecast, Left to Spend, Credit Cards page, email |
| Social Security boost | Extra take-home per paycheck once the wage base is met | `ss_paycheck_boosts`, `SSWageBaseTracker`, `pay_year_dates` (services/forecast_engine.py); month model calls them | Forecast, Recurring, Leftover |
| Weekend shift | Posting day moves off a weekend; override keyed by natural due date everywhere | `_adjust_for_weekend`, `_matches_schedule`, the override lookup in `build_forecast` (services/forecast_engine.py); `build_month_base` (services/month_base.py) and `upcoming_bills` (services/upcoming_bills.py) key by the natural date | Forecast, Recurring, Upcoming bills |
| Card bill in month | Whether a card-paid recurring bill belongs to a month (quarterly lands whole in its due month) | `is_card_bill_in_month` (services/forecast_engine.py) | Month model, forecast |
| Change history | Every headline figure (eight figures from the budget snapshot, Leftover from the month summary, Available to Spend, checking balance, each card's next payment) stored with its explain tree, and what moved between two readings | `record_snapshot`, `collect_headline_metrics` (services/metric_history.py); `changes_for`, `explain_change` (services/metric_diff.py); `/history` (routers/history.py) | What-changed view on each figure |
| Upcoming bills | Next occurrence per bill with override amounts | `upcoming_bills` (services/upcoming_bills.py), `_next_fire_date` (services/summary_generator.py) | Dashboard card, daily email |
| Real spending (rule) | Whether a row is spend, income, a transfer or a card payment, and its signed amount: card payments and own-account transfers are neither, savings-category rows are transfers, refunds net as negative spend, an income-category debit reduces income | `classify_checking`, `classify_card`, `classified_rows`, `spend_totals` (services/real_spend.py); description checks `is_card_payment`, `looks_like_internal_transfer` (services/spending_helpers.py), `card_matches_description`, `looks_like_card_autopay` (services/card_matching.py) | everything below |
| Category / merchant totals | Real spending per category or merchant over a range | `category_totals_for_range` (= `spend_totals().by_category`), `merchant_totals` (services/spending_helpers.py, both over services/real_spend.py); `spending_breakdown` (services/budget_snapshot.py) | Weekly digest, Budget overview, snapshot explain |
| Spending page charts | Monthly, line items, by category, by card, yearly, rolling, Sankey, merchants | `spending_monthly`, `spending_line_items`, `spending_monthly_by_category`, `spending_by_category`, `spending_by_card`, `spending_yearly_trends`, `spending_rolling_monthly`, `spending_sankey`, `spending_by_merchant` (routers/spending.py), all reading `_spend_rows` / `classified_rows` (services/real_spend.py) | Spending page |
| Budget actuals | Real spend per budget line, split checking / cards; savings-type lines show money moved to savings | `compute_overview` (services/budget_calculator.py) over `classified_rows` and `savings_moved_rows`; `merchant_totals` use in routers/budget.py; `/export/budget-report` (routers/exports.py) reads `compute_overview` | Budget page, budget export |
| Monthly summary / Month in Review | Category totals, debits, credits, month-over-month change, net cashflow | `_month_spending_by_category` (= `spend_totals`), `generate_summary` (services/summary_generator.py) | Monthly email, Month in Review, `/spending/monthly-summary` |
| Weekly digest | Trailing 7 days of spending plus forward balance risk | `generate_weekly_digest` (services/summary_generator.py) | Weekly email, `/spending/weekly-digest` |
| Daily email | Headline figures, cards, upcoming, stale-connection notes | `generate_daily_summary` (services/summary_generator.py) | Daily email |
| Available to Spend | This month's income (all frequencies, Social Security boost) - bills (overrides, quarterly in its due month) - one-offs (funded netting) - real spending so far not already in bills or one-offs, refunds netted, plus fresh card pending. No budgets. Its info panel walks to Left to Spend | `available_to_spend` (services/available_to_spend.py); a balance-only card (no itemized feed) counts as Left to Spend counts it, through `balance_based_card_spend` and `transaction_fed_card_ids` (services/card_spending.py), with card bills taken per card | Dashboard card |
| Pacer add-backs / discretionary spend | Real spending in a range for the weekly pacer, with recurring card charges added back | `discretionary_spend_checking`, `discretionary_spend_card` (spend verdicts from `classified_rows`, minus recurring bills, Groceries/Savings lines and verified planned transfers), `discretionary_spend_in_range`, `compute_weekly_spendable` (services/spendable_pacer.py) | Dashboard weekly allowance |
| Wish List plan | Earliest safe date to afford a wish, using forecast plus cushion | `build_plan`, `earliest_safe_date`, `effective_cushion` (services/wish_plan.py); `wish_math.py` | Wish List page |
| Planned expense settlement | A planned one-off settles when a matching real charge appears | `auto_settle_planned_expenses`, `settle_after_sync` (services/planned_auto_settle.py) | Month model, forecast, Recurring |
| Tax estimate | Federal, state and FICA estimate from the tax profile | `estimate_taxes` (services/tax_service.py), `tax_estimate`, `tax_summary` (routers/spending.py) | Tax export page |
| Net Position | Active checking accounts' posted balances minus active cards' statement balances due, with its receipt | `net_position` (services/net_position.py); `GET /accounts/net-position` (routers/accounts.py) | Dashboard |
| Cycle spend | Current balance minus balance due plus pending (`card_pending`, never the raw hand-typed field), floored at 0; "after pending" is the balance plus pending | `card_cycle_figures` (services/net_position.py), exposed as `spent_this_cycle`/`after_pending`/`pending_effective` on `CreditCardOut` | Dashboard, Credit Cards |
| Budget track totals | Each Track line's available (Budget plus rollover when enabled) and left, and the headline budgeted / available / spent / left / percent / over-count, held at cents per line; the Committed and Flexible footer of the listed groups | `track_totals`, `line_available` (services/budget_track.py), carried on `BudgetPlanOut.track_totals`, `PlanTrackLine.available`/`left` and `committed_visible_total`/`flexible_visible_total` (services/budget_plan.py) | Budget page |
| Spending averages | Average of the monthly bars (more than one month); each category's mean over the full months shown, current month excluded; a parent category's own (direct) spend | `mean_total`, `monthly_averages`, `direct_actual` (services/spending_figures.py), exposed as `monthly_average` on `/spending/monthly` and `/spending/monthly-by-category` and `direct_actual` on `/spending/by-category` | Spending page |
| Recurring monthly equivalent | An item's amount restated per month for every frequency, paused items included; a seasonal item (active_months) is 0 in an off month, not averaged | `monthly_equivalent` (services/recurring_math.py), on every item of `/recurring/breakdown` (`ongoing`, `ending`, `inactive`) | Recurring page |
| Forecast anchor moved | A day checkpoint moved the walked balance by 0.005 or more (checkpoint minus yesterday's balance plus the day's settled lines) | `ForecastEntry.anchor_moved`/`anchor_delta` (services/forecast_engine.py) | Forecast page |
| Kept amount and the low it covers | What a bonus allocation `keep` step adds to checking beyond the split without it, against the uncapped need (cushion plus extra floor minus the dry-run low from payout to the next bonus); `reason` says covered, partial, not needed or shortfall rule | `waterfall`, `_split_group`, `next_payout_preview` (services/bonus_allocation.py); `POST /bonus-plans/allocation/preview` | Settings, bonus allocation preview |
| Net worth | Assets = manual assets plus active account balances; liabilities = manual liabilities plus active card current balances; net worth = assets minus liabilities (decision b). An overdrawn account lowers assets. One recipe for the live view and the stored daily snapshots | `net_worth_totals` (services/net_worth.py), called by `get_totals` and `capture_snapshot` (routers/networth.py) | Net Worth page, Net Worth history |
| Checking balance with pending | Posted balance plus every live pending row, credits and debits alike, only while an active Plaid link keeps the snapshot live; otherwise the posted balance. The same service gives each account's month start and percent change (start = posted balance before this month's actual flow) | `account_balances` (services/account_balances.py), whose after-pending figure is `checking_balance_with_pending` itself (pending part = after minus posted), over `checking_pending_rows`, `pending_snapshot_is_live` (services/pending.py); `GET /accounts/balances` (routers/accounts.py) | Sidebar list, total and % badge, Dashboard Checking card |
| Transactions running balance | Each pending row's balance walking forward from posted (oldest first; the last equals the after-pending balance); each posted row (actual rows only, the same rows as the month's flow) with its balance right after it posted, walking backward from posted (newest first) | `running_balance` (services/account_balances.py) over `checking_pending_rows`; `GET /accounts/{id}/running-balance` (routers/accounts.py) | Transactions page Balance column (checking tab) |
| Spending by source | Discretionary, fixed and total spend by where it landed (Checking or a card), each category filed by its own discretionary flag so the parts add to the headlines | `merge_breakdowns` (services/spending_figures.py), `discretionary_by_source`/`fixed_by_source`/`total_by_source` on `SpendingOverview` (`spending_by_category`) | Spending page headline cards |
| Combined savings balance | Every active savings account's projected balance added up per day (money market excluded), from the same quarter walks as the Forecast tab | `combined_savings_balances` (services/savings_series.py); `GET /forecast/combined-savings` (routers/forecast.py) | Forecast chart savings bars |
| Discretionary left | Discretionary budget minus discretionary spend (negative = over) | `discretionary_left` (services/spending_figures.py), on `SpendingOverview` (`spending_by_category`, routers/spending.py) | Spending page, Discretionary card |
| Bill variance | An override's actual amount minus the item's projected amount | `bill_variance` (services/recurring_math.py), on `BillAmountOverrideOut` (`_to_out`, routers/bill_overrides.py) | Recurring page |
| Quarter checkpoint conflict | Saved quarter-end balance minus the forecast close, and whether they differ by more than $1 | `checkpoint_delta` (services/forecast_walk.py), `checkpoint_conflict`, on `QuarterSummary` (`_attach_quarter_checkpoints`, routers/forecast.py) | Forecast page |
| Balance Flow headline | Month-to-date change (last balance through today minus the month's first) and drift from forecast (last balance minus the saved start-of-month forecast for today); drift is blank without a baseline | `balance_flow_figures` (services/forecast_baseline.py) over `build_forecast` and the saved `MonthlyForecastSnapshot`; `GET /forecast/balance-flow` (routers/forecast.py) | Dashboard Balance Flow card |
| Calculation version | Hand-bumped integer naming the current calculation meaning | `CALC_VERSION` (services/calc_version.py) | Explain panels, changelog below |
| Contingency plan (floor, emergency fund balance, surplus, cut list) | Floor = 3x essential monthly burn (active essential recurring expenses via `monthly_equivalent`, plus the Groceries budget allocation); emergency fund balance = active savings/money-market accounts flagged `is_emergency_fund`; surplus = balance minus floor; cut list = active non-essential expenses, biggest first | `get_contingency` (routers/recurring.py) over `emergency_fund_balance` (services/contingency.py), `monthly_equivalent` (services/recurring_math.py) and `budget_allocation_total` (services/month_base.py) | Contingency planning page |

## Shared primitives

The provenance table above names the function for every figure; the sections below give each
primitive's rules.

### 1. Month model
`backend/services/month_base.py`. `build_month_base(db, user, year, month, extra_items=None)` returns
a `MonthBase`: every income, bill and one-off occurrence in the calendar month, their totals, and
`left_over`. The Recurring strip (`build_month_summary`), the Dashboard's Leftover
(`leftover_parts`) and the pacer all read it. `card_bill_occurrences(base)` picks the card-linked
bills out of it. Rules:

- **Occurrences:** every active recurring item that fires on a day of the month, except
  `credit_card_payment` items and items excluded from the forecast (`include_in_forecast` false,
  so excluded income is out of Leftover too). `extra_items` are a scenario's never-saved proposals.
- **Overrides** (`BillAmountOverride`) replace the item's amount on its natural due date.
- **Weekends:** the month model lists a bill on its natural due date. The forecast shifts only the
  posting day (see the weekend rule below); the override is keyed by the natural date either way.
- **Quarterly and yearly bills** land whole in their due month (`periodic_due`), never divided.
- **Social Security boost:** `ss_paycheck_boosts` (forecast_engine) adds the extra take-home to each
  paycheck once the wage base is met, so a month with two boosted paychecks counts two boosts.
- **One-offs:** a planned one-off counts on its expected date, or its settled date and actual amount
  once settled. A one-off funded from savings (`funding_account_id`) also adds an equal inflow, so it
  nets to zero. A planned inflow (a refund) adds to Leftover.
- **Leftover:** income - bills - one-off outflows + one-off inflows - committed savings - the
  Groceries budget. Under `pull_from_savings` nothing is set aside for savings.

Parity: `tests/test_month_leftover_parity.py` and `tests/test_parity_headline.py`.

### 2. Card-payment model
`backend/services/card_payment_model.py`. `card_payments(db, user, account, start, end, *,
include_unbilled_card_bills, proposal=None, today=None)` returns the `CardPayment`s (card, due date,
amount, `locked`, `basis`) a checking account pays in the window, card by card;
`card_payment_plan` adds the overdue payoffs. `build_forecast` injects them ("CC Payment" when
locked, "CC Estimate" otherwise) and the snapshot's explain notes read their `basis`
(`_cc_basis_note`). A savings account draws none. Per card, in this order:

- **Locked payoff:** `balance_due` on `next_payment_date`, less any payment already pending at the
  bank, except a pending debit that pays the previous statement: one the card already shows as a
  payment credit dated on or before the close of the statement `balance_due` holds, left over after
  the card's credits are paired with posted checking debits first (oldest first, each used once),
  one debit per credit. Nothing is filtered when `balance_due` is 0. A due date inside the last week still unpaid is *overdue*: still a payoff, re-planned onto
  today after the auto anchor. A due date older than that rolls forward to the next real one. A due
  date reached with nothing due is a paid statement: that month gets no payoff and no flat estimate.
- **Cycle estimate:** the cycle after the payoff. `carried` (running balance + `card_pending` -
  `balance_due`, never below 0) + subscriptions that post before the statement closes - any excess
  of pending payments over the statement. Anchored to today, not the window start. When a stale due
  date lands on the same date, the two merge into one locked line.
- **Second hop:** one more cycle, only for cards with a `monthly_spend_estimate`, from fresh
  pending alone (zero when the pending came from the bank feed: it is already in the carried
  figure).
- **Flat estimate:** `monthly_spend_estimate` on each due date no real payment covers. Without one,
  the card's own subscriptions, routed to the due date of the statement that carries them
  (`subscription_flat`).
- A card with a recurring `credit_card_payment` item, or a payment marked sent and awaiting sync, is
  skipped: something else already pays it.
- **Payment in transit:** the card's feed shows a payment credit (negative, payment wording per
  `is_card_payment`, dated in the last 10 days) that no checking debit covers yet (holiday ACH
  delay). Credits are paired oldest first with debits that pay that card (posted or pending, from
  5 days before the credit; `match_payment_card`), each debit used once. A posted debit with
  card-payment wording that pins no single card covers the remainder when its amount is within
  `_FULL_COVERAGE_SLOP`. What is left above the slop becomes one "Payment in transit: {card}" line
  on today in `build_forecast`, applied after today's anchor, manual or auto (the bank has not
  seen it, so a hand-read balance still includes the money). It clears itself once the debit
  posts or goes pending. No line when the card has the manual payment-sent marker, or when
  `balance_due` is above the slop and `next_payment_date` is on or before the latest credit (the
  locked/overdue payoff still charges that statement).

Pending is always `card_pending(card, today)`; the model never reads `pending_charges`. A balance-only
card (no transaction feed) has no spend rows, so the payments come from its balance.

`include_unbilled_card_bills=False` (Safety Margin's walk) leaves this month's not yet charged card
bills out of the cycle estimate because Safety Margin subtracts them itself
(`cc_budget_total`). Every path honors this: the cycle estimate, and the subscription fallback
(no estimate, or charges past the cycle's close), skip a charge still to come in today's month that is on
that month's card-bills list; before v8 the fallback kept them and took each off twice. That total includes a scenario's proposed card bills (negative ids,
`card_bill_occurrences(base, include_proposed=True)`), which the safety walk drops from the payment
too; before v5 nothing subtracted them. Proposals are not in posted card spending, so they stay out
of `charged_so_far` and the pacer's card-bill take-out. Tests: `tests/test_card_payment_model.py`
(the golden test pins every line the forecast draws for each path).

An early-charged card bill (v18/v19: its real charge is already on its card, its own date still ahead) is added back in Safety Margin only when the walk's low falls on or after the card payment that holds the charge (v20), read off the walk's own card-payment lines by `ForecastTransaction.card_id` (v21, never the label). The holder is the payoff of the statement the charge landed on (`_card_payoff_date_for_charge` of the charge's date): a locked payoff on that date when the walk has one (a charge made before a close sits on that closed statement; inside that locked payoff's own dip the floor adds the payment back, so a low there does not hold the charge yet, v22), else the card's cycle-estimate payment (the charge is in its `carried`), else for a card with no estimate the subscription-fallback payoff for the bill's date. A low before the holder keeps the bill subtracted; so does a bill with no holder in the lookahead. A posted early charge dated after the card's last balance refresh (`CreditCard.balance_as_of`; no stamp means trust the balance) is not in the card's balance or cycle estimate yet, so it is not added back either (v21), except on a no-estimate card whose fallback payoff carries the bill itself; a pending charge is always in the card's pending figure. Left to Spend keeps its add-back whole: card spending holds the real charge there, and the Forecast tab's cycle estimate and the pacer are unchanged.

The Safety Margin panel starts from the low day's real projected balance and lists each locked payment added back as its own "Locked <card> payment added back" row, so the rows sum to the floor Safety Margin uses. The risk banner and weekly digest decide the day on the floor candidate but report that day's real walk balance, the figure the Forecast tab shows.

### 3. Real-spending rule
`backend/services/real_spend.py`. One verdict per row; every spending and income total
reads it (Spending page charts, Sankey, Budget overview, weekly digest, monthly email,
Month in Review, Left to Spend's card spending, pacer).

Verdicts, checked in this order:

- **Checking rows** (only `is_actual` ones; `classify_checking` raises on a planned row):
  1. `card_payment` when the description matches an active card (`card_matches_description`)
     or reads like a card payoff (`looks_like_card_autopay`, which also catches a card no
     longer active).
  2. `transfer` when the description is an own-account transfer
     (`looks_like_internal_transfer`) or the row is under a savings-type category. Both
     directions: a transfer back from savings is not income either.
  3. `income` under an income-type category, signed: a debit there (a paycheck reversal)
     is negative income.
  4. `spend` for any other debit. A "Zelle payment to <person>" stays spend; only
     own-account wording is a transfer.
  5. A credit whose description matches a spend debit in the 90 days before it
     (`REFUND_LOOKBACK_DAYS`, whatever the query window) is a refund: negative `spend`. Any other credit is `income`.
- **Card rows** (`classify_card`): `card_payment` for payment wording (`is_card_payment`),
  `transfer` under a savings-type category, otherwise `spend` with the row's sign, so a
  refund is negative spend. Card rows are never income.

Amounts: spend and income are signed (refunds negative); transfers and card payments carry
their magnitude. Totals are never clamped: refunds larger than charges make a category
negative. The Sankey diagram alone omits non-positive flows, because it can't draw them.

Entry points: `classify_checking` / `classify_card` for one row; `classified_rows` for a
window, with the Spending page's `account_id` (checking side) and `card_id` (card side)
filters; `spend_totals` for `by_category`, `spend` and `income`. A balance-only card (no
transaction feed) has no rows and contributes nothing. Callers layer their own exclusions on
spend verdicts, never a second rule: the pacer drops recurring bills, the Groceries/Savings
lines and verified planned transfers; a card bill whose posted charge arrived before its date nets out
at the charge's date (`card_bill_early_charge`, v19). `filter_real_spend` (spending_helpers) keeps spend and
income rows for list views; `/spending/available-to-spend` reads it through `services/available_to_spend.py`.

Savings-type budget lines: their actual is money moved into savings, not spending.
`savings_moved` / `savings_moved_rows` (real_spend.py) sum the transfer verdicts on checking
debits and card charges filed under a savings-type category (a credit pulled back out is not
subtracted). `compute_overview` uses it for those lines only, so the Track Budgets "spent"
figure and `apply_rollover` see it; every spending total still excludes it.

Parity: `backend/tests/test_real_spend.py::test_all_spend_surfaces_agree` and
`backend/tests/test_parity_headline.py` (last month's spend across Month in Review, the Sankey, the
Budget overview and the weekly digest).

### 4. Pending and thresholds
Pending charges: `card_pending(card, today)` in `services/pending.py` is the only reader of
`CreditCard.pending_charges`. It returns the sum of the card's `CardPendingTransaction` rows
(floored at 0) when the card has any; otherwise the hand-typed field, only if
`pending_charges_updated_at` is within `PENDING_FRESH_DAYS` (7) of `today`; otherwise 0. A stale or
unstamped figure is never carried forward. A synced card whose pending list just went empty has
the field set to 0 by sync, so it reads 0. Writers (`bank_sync_service`, the credit-cards router)
touch the field; nobody else reads it.

Checking pending: `checking_pending_debits(db, account, today, card_payments_only=...)` returns the
Plaid `AccountPendingTransaction` debits, only while an active Plaid link keeps the snapshot live
(`pending_snapshot_is_live`). `card_payments_only=True` keeps the debits `match_payment_card` pins
to one active card (the forecast's rule). `checking_pending_rows` returns every live pending row, credits
included, and `checking_balance_with_pending` is the posted balance plus all of them (decision (a) below).
`account_balances` (services/account_balances.py) wraps it per active account for `GET /accounts/balances`, which
the sidebar and the Checking card read.

One cushion: `cushion_for(user)` (`services/cushion.py`) is read by the 3-month low, `/risk`
(`threshold` is the cushion; `status` is `cushion_status` of the window's lowest balance, skipping locked payoff dips (but not a below-$0 day) via `walk_risk`, so `at_risk`
stays true for both amber and red) and the Wish List. `PUT /wish-list/cushion` writes
`users.safety_cushion`. `accounts.low_balance_threshold` and `wish_settings.cushion` stay in the schema
but nothing reads them. `database.migrate_cushions(db, apply)` folds an old non-default value into
`safety_cushion` (wish setting first, then the primary checking threshold); startup runs it only with
`CUSHION_MIGRATION_APPLY=1`.

### Forecast walk policy
`standard_walk(db, user_id, account_id, as_of, end, purpose="display", **extra)` in
`backend/services/forecast_walk.py` is the walk every consumer reads: Safety Margin and the displayed
lows (`_lookahead_window`), the risk banner (`/forecast/risk`), the weekly digest risk, upcoming bills
(paycheck amounts and dates), the Wish List and the start-of-month baselines. It starts at
`as_of - WALK_LOOKBACK_DAYS` (45). `purpose` picks the flag: `display` keeps this month's not yet
charged card bills in the next card payment (`include_unbilled_card_bills=True`, the Forecast tab);
`safety` leaves them out because Safety Margin subtracts them itself. `extra` passes `overrides` and
`proposal` through. Callers that only want today onward slice with `walk_from`.

The horizon (today - 45 days) lives in `build_forecast`, so every start agrees with the standard walk
from the horizon on:
- A start after the horizon (a calendar month, today, a future month) opens on a bridge walked from
  the horizon, with the caller's flags. A recurring item due since the horizon and still unmatched
  counts as not yet posted.
- A start at or before it (the year views, `/monthly-summary`) walks its history as before, then
  re-seeds at the horizon to the bank balance less the actuals since. An old unmatched projection or an
  old checkpoint stays in the history and stops there.
- A recurring item matched earlier in the start's month (or within 3 days before the start, for biweekly and weekly) stays suppressed: `build_forecast` reads the linked actuals for that match from a separate query reaching back before `start_date`; balances and on-date actual lines still read only from `start_date`.
- A walk that reaches today reverses today's actuals from the bank balance too (it re-applies them).
- The card cycle after a locked payoff is anchored to today, not to the window's start.

The engine reads `date.today()`, so the horizon is today's; pass `as_of` = today.

Callers that keep a custom range say so in a comment: GET /forecast (any client range), `/multi-year`,
`/monthly-summary`, `build_quarters`. `has_unsettled_projection` probes a single day.

**Weekend rule.** A `BillAmountOverride` (statement amount) is keyed by the item's natural due date.
The weekend shift moves only the posting day: a bill due Saturday posts Friday at the override amount.
The forecast looks the override up on the natural date; the month model and upcoming bills key by it
too. For a paycheck the override replaces the base amount and the Social Security boost still applies,
so upcoming bills shows the forecast's paycheck amount as it is.

### Guards and parity tests

Three tests keep the layer from eroding; all run in the normal suite.

- `backend/tests/test_parity_headline.py` builds one fixture (a paycheck past the Social Security
  base, a weekly card bill, a quarterly bill, a savings-funded one-off, a refund, a pending charge)
  and requires the same value from every surface: Leftover (`build_month_base`,
  `/recurring/month-summary`, the snapshot), the lowest point (snapshot vs the `/forecast` endpoint
  with the floor mask), each card's next payment (forecast line, snapshot explain, `card_payments`)
  and last month's spend (Month in Review, Sankey, Budget overview, weekly digest). It also checks
  that Available to Spend's walk replays to the snapshot's Left to Spend, that Net Position is
  checking posted minus cards due, and that the live net worth and the stored snapshot are equal.
- `backend/tests/test_calc_guard.py` is an AST scan of `routers/` and `services/`. It fails on
  `sum(...)` or `+=` / `-=` over `amount`, `pending_charges`, `balance_due` or `current_balance`
  outside the shared-layer modules, in `routers/` only, on a bare `a + b` / `a - b` over a money attribute (`amount`, `*_amount`, `*_balance`, `budgeted`, `actual`, `variance`) with no literal operand (it cannot see money held in a neutrally named local), and on any read of `.pending_charges` outside `pending.py` and
  the code that writes it. Its allowlist is a module list for the shared layer plus a
  function-by-function list of presentational code and writers, each with a reason; an entry that no
  longer matches a violation fails the test. Adding a module to the allowlist needs a line in this
  document: the shared-layer modules are `month_base`, `real_spend`, `pending`, `forecast_walk`,
  `forecast_engine`, `card_payment_model`, `cushion`, `budget_track` (Track Budgets figures), `spending_figures` (Spending averages, direct spend, source splits, discretionary left), `card_spending` (per-card spending this month, balance-only fallback), `savings_series` (combined savings balance), `recurring_math` (monthly equivalent, bill variance), `forecast_baseline` (saved month baseline, Balance Flow figures), `account_balances` (pending-adjusted balances), `net_worth` (assets, liabilities and net worth), `net_position` (Net Position and card cycle figures), `available_to_spend` (Available to Spend and its walk to Left to Spend), `calc_version`, `tax_service` (tax estimates),
  `contingency` (the emergency fund's balance for contingency planning),
  and the writers `bank_sync_service`, `plaid_sync_service`, `import_service` and
  `planned_auto_settle`, plus `statement_reconcile` (matches a statement's credits to synced card
  rows, not a headline figure). The scan also covers SQL `func.sum(...)`.

- `frontend/tests/moneyGuard.test.ts` (`bun test`) scans `frontend/src/**/*.{ts,tsx}` for a
  `.reduce(` that adds or subtracts, for `+` / `-` between `parseFloat(...)` / `Number(...)` results,
  between "money locals" (a `const`/`let` whose name or initializer names a money identifier, so
  `left = discBudget - disc` is caught), and for `+=` / `-=` loops over them. Money identifiers:
  `amount`, `balance`, `pending`, `actual`, `budget`, `available`, `total`, ... Sort comparators
  are ignored. Fix a hit by moving the figure to the
  backend. Its allowlist (path plus snippet, with a reason, stale entries fail) holds only
  presentational code and unsaved-form previews. Percent ratios over backend figures may stay (allowlisted by entry)
  (decision (c)).

## Amazon order history (context only)

Amazon order data is **never an input to money calculations**. No headline figure
(Safety Margin, Left to Spend, forecast, budgets) reads it. The sums in
`services/amazon/summary.py` (month, person and type totals, and the coverage figure in
`_coverage`, which is in the `calc_guard` allowlist as "Amazon context only") are for the
Amazon tab only.

Tables: `amazon_imports` (one row per upload), `amazon_order_items`, `amazon_refunds`,
`amazon_type_rules` (keyword to category) and `amazon_asin_types` (remembered item types).
Their links never block a delete: removing a matched card/checking transaction or a category
clears the item's/refund's link (`ON DELETE SET NULL`), and a deleted category takes its keyword
rules and remembered types with it (`CASCADE`). SQLite can't alter a foreign key, so startup
(`database.rebuild_amazon_tables_if_old`) rebuilds an Amazon table still in an older shape only
when it is empty; one holding rows is left as is.

Dedupe keys: items `(user, member, order_id, line_no)` and refunds `(user, member, order_id,
line_no)`, where `line_no` is the row's position among all of that order's rows in the file,
counted before cancelled/pending/Whole Foods rows are dropped, so a row changing status between
exports never renumbers the others. On re-import an unshipped item is updated in place, and an
earlier unshipped line the new file's copy of the order no longer lists (cancelled) is deleted.
A refund (real ones carry no ASIN) is typed like its order's items when they all share one type,
else Uncategorized.

Matching links a shipment (items of one order shipped the same day) to any card or
checking transaction whose text reads as Amazon retail (`match.is_amazon_retail`: Whole Foods,
Prime Video, Kindle, Audible and Amazon Store Card payments are excluded). A charge is used once:

- Pass 1, one-to-one: each shipment takes at most one charge.
- Amount within $0.01, and the charge date from -1 to +3 days of the shipment's ship date.
- Ties prefer the charge whose card last 4 matches the shipment's payment card, then the nearest date.
- Pass 2: a charge left unused may cover 2 to 4 still-unmatched shipments whose amounts sum exactly to it. The subset is limited to one household member's shipments (same date window) and to the 12 nearest-dated candidates (`MAX_COMBO_CANDIDATES`).
- Refunds match card credits (amount within $0.01) with the credit date from -2 to +5 days of the refund date.

Uploads go through `BodySizeLimitMiddleware` (`backend/middleware.py`): a pure ASGI cap on
`POST /api/amazon/preview` (51 MB) and `/api/amazon/confirm` (64 MB), enforced on the declared
Content-Length and again while the body streams, before any parsing or spooling.

## Spending insights (context only)

The spending-insights endpoints (daily totals, what-changed, pace, history, and the optional `variable_only` filter on the existing spending endpoints) are read-only context for the Spending page. No headline figure reads them. `variable_only` defaults to off, so existing output is unchanged, and it never touches `classified_rows` in `services/real_spend.py`. The constant-expense rule: a spending line is constant if and only if it is NOT linked to a Recurring item marked "amount varies", AND either its own category is non-discretionary (fixed) or it is linked to any Recurring item. Uncategorized lines with no Recurring link are variable.

## Decisions log

Settled by the principal. Record any behavior change here.

- **Quarterly bills** land whole in their due month, everywhere. No dividing by three.
- **Savings-funded one-offs** net to zero in Leftover, matching the forecast.
- **Income items excluded from the forecast** are excluded from Leftover too.
- **Displayed lowest points** (dashboard, email) equal the Forecast tab's balances. Their explanations (and Safety Margin's starting row) are a ladder read off the same walk (`low_point_ladder`, services/low_point_explain.py): `Bank balance` is the `checking_balance` reading (posted plus live pending rows); one `Forecast adjustments to today` row reconciles it to the walk's close-of-today balance with named children (pending deposits the walk does not count, pending non-card charges it leaves to the projected bill, walk lines the bank does not hold yet, projected items dated today or earlier still in the walk, and any `Other difference`); then `Money in`, `Bills`, `Card payments`, `Other planned` list each later entry through the low date as `<name> (<Mon D>)`, plus ` · estimate` until it posts; a moved checkpoint is a `Balance correction` child. It must replay to the low exactly, else the single row stays. They include a locked statement-payoff dip (labelled "after the {card} statement payment"). Safety Margin hides only the locked payment itself (see below), not the whole day.
- **Safety Margin** covers today through the payment date of the card statement being spent into now (the card with the latest payoff; ties go to the earliest close; the close is the next statement day strictly after today, since a charge made today, on a close day, lands on the next statement; this is where a new charge goes, not a rule for posted rows, which dated on the close day belong to the closing statement). A payoff whose statement already closed stays locked and is added back, not hidden: from the locked payoff through to the next income day, each day's floor candidate is its projected balance plus the locked payoff amounts that started or joined that stretch (`floor_balances`, services/forecast_walk.py; a locked payoff is a projected `is_cc_locked` line or an actual debit matching an active card, including "Payment in transit"). Everything else on those days counts, including another card's estimate due the same day and ordinary bills. The reported amount is the candidate balance and the date is the day it is lowest. The risk banner and digest read the same candidates; the displayed lows stay true balances. The open cycle's payoff counts. With no card that has a statement day and due day, it covers today through the end of next month. `safety_margin_per_day` spreads it over the days until that statement closes, today included. Left to Spend and Spendable stay on the calendar month.
- **The 3-month low is a warning:** amber below the user's cushion, red below $0. The cushion is a user setting, default $1,000.
- **Planned expenses auto-settle** when a matching real charge (pending or posted) appears at sync.
- **Available to Spend is rebuilt, not retired.** Streamline where numbers are calculated.
- **History is recorded** at each bank sync and each email. The "why" view is available everywhere in the app; the dashboard is the primary place.
- **Architecture documentation** for new people and AI is required.
- **Available to Spend (rebuilt)** (calculation v11) is figured "before budgets": this month's income minus bills minus one-offs minus real spending so far, without the groceries/savings budgets, for the whole calendar month. Its info panel walks to Left to Spend (subtract budgets, then card and pending adjustments).
- **Real-spending verdicts, applied to every total:** refunds net against spending; transfers to savings or between your own accounts are not spending; a debit filed under an income category reduces income (for example a paycheck reversal).
- **One cushion everywhere.** The risk banner, the 3-month low and the Wish List all use the single cushion (default $1,000): amber below it, red below $0. The per-account `low_balance_threshold` and the Wish List cushion are retired; any existing non-default value migrates into the single setting.
- **Overrides are keyed by the item's natural due date.** The weekend shift moves only the posting day.
- **Budget export = Budget page.** `/export/budget-report` emits `compute_overview` rows: actuals are positive real spend including cards, budgeted uses the overview's month fallback, savings lines show money moved to savings, income lines show 0. Child rows are named "Parent / Child" and parents carry "Includes subcategories" = yes, because a parent's actual already includes its children. To total the file, sum the top-level rows (no ' / ' in Category); a flagged parent row already includes its subcategories and any spend filed directly on the parent (calculation v7).
- **A pending-adjusted checking balance (decision (a))** is the posted balance plus every live pending row, credits and debits alike, and only while the pending snapshot is live; otherwise it is the posted balance. The sidebar's month percent change is measured from the posted balance before this month's actual (non-planned) transactions, over the absolute start, and is blank when the start is under one cent. The month flow counts actual (non-planned) transactions only; planned rows never move it. The forecast keeps its own card-payment-only pending debits (`checking_pending_debits`).
- **Net worth (decision (b))** uses one definition everywhere, the one stored history already used: assets = manual assets plus active account balances; liabilities = manual liabilities plus active card current balances. Net worth itself is unchanged; only the Assets and Liabilities subtotals moved.
- **Percent and share ratios (decision (c))** over figures the backend already sent (a progress bar's percent of budget, a pie slice's share of the total) are presentational and may be computed in the frontend. Anything that adds or subtracts money is not.
- **Workflow:** build in the live working tree. Take a `backup_database()` copy before schema changes, and run a before/after on a database copy for any step that moves a visible number.
- **Change-history causes rank by dollar size.** A grouped source event (a new or dropped pending charge, a posted row) and a receipt-line cause compete on the same `abs(amount)` scale for the headline and the itemized receipt. A calculation-change note and a new-month note still lead unconditionally, since each is a complete top-level explanation rather than an event competing on size; a derived figure's inherited parent causes carry no dollar amount of their own either, but they are a substitute for one ranked line rather than a top-level explanation, so they trail behind every sized cause instead of leading.
- **A one-off can be split into 2-6 dated installments.** One shared name and payment method, each leg clears on its own through the existing auto-settle matcher; deleting any leg cancels every installment that hasn't cleared yet, and opens a cancelable refund-watch for any that already did. No calculation changed -- only what a one-off can be created as and how deleting one behaves.
- **Bonus allocation** (`services/bonus_allocation.py`) moves part of a landed bonus to savings accounts on the payout day, as an ordered waterfall of steps: `fixed` dollars, `percent` of the bonus, `keep`, and `rest` (always last). Whatever no step moves stays in the source account. The "bonus can't cover the fixed amounts" shortfall rule looks at the `fixed` steps only; a `keep` step never makes a bonus short.
  - **`keep` step ("cover the low until the next bonus").** `account_id` is the account the money stays in (the bonus's source account, checking only; a keep step only applies to payouts into that account), `round_to` rounds UP (default $1,000), `value` is an optional extra dollar floor on top of the cushion. At most one per allocation. The reserve for a payout on date `d` is sized by a dry-run forecast of the source account from `d` through the day before the next bonus payout into that account (`d` + 365 days when none is within 400 days) with every keep step reserving 0, everything else as configured. `low` is the lowest projected balance in that range; `need = cushion + value - low`; the reserve is `need` rounded up when `need > 0`, else 0, and is capped at what remains in the waterfall at the step's position (earlier steps win, later steps such as `rest` get what is left). The keep step produces no transfer.
  - **What the keep step guarantees.** The money that stays in the source account rises by at least `need` versus the same split with no keep step (the dry run is that no-keep walk, so this is what lifts its low to the cushion). Holding back the reserve alone does not do that when a later step is a `percent` leg (a share of the total, unmoved by what is held) or rounds coarser than the keep step. So after the later legs are computed, any shortfall is cut from them, last step first, each cut rounded UP to that leg's own `round_to` (the leg stays a multiple of it). Earlier steps are never cut. When the bonus is too small the later legs reach 0 and the keep is partial. `split_bonus` stays pure: the sizing hands it the reserves and the needs as plain mappings.
  - **Cost, and a memo.** The dry run for the payout dated `d` passes `size_keep_steps=False` and `keep_sizes_upto=d` through `build_forecast` to `allocation_transfers`, and `build_forecast` passes both on to its bridge walk. Payouts dated before `d` use their own memoized reserve inside it (so a later payout is sized from the same balance the real walk has, not one that pretends last year's reserve was moved away); payout `d` and every later one reserve 0, so a dry run never sizes the payout it is sizing or a later one. `allocation_transfers` sizes payouts in date order, so each earlier payout is a memo hit: one dry run (plus its bridge) per payout, not a tree of them (a 4-year scenario view with 2 bonuses a year went from 257 dry runs to 4). Every `build_forecast` walk calls `allocation_transfers`, so the reserve is memoized per (user, payout date, source account, step config, scenario overrides, scenario proposal identity, today) in `Session.info`, dropped on any flush, commit, rollback or bulk write through that session. A scenario `proposal` is keyed by `id()` for the life of the request (the entry holds the proposal, so the id cannot be reused).
  - **Preview.** `POST /bonus-plans/allocation/preview` takes the unsaved allocation settings, sizes the next payout the same way (nothing is written) and returns the split, the low (date and amount), the uncapped `need`, the `amount` the keep step really adds to checking (stays with it minus stays without it), what `leftover` stays in checking anyway, the `still_needed` gap (`need` less `amount`, never below zero), and a `reason`: `not_needed` (the low stays above the cushion), `covered` (the amount reaches the need), `partial` (the bonus is too small, or the steps before the keep step take the rest) or `shortfall_rule` (the bonus is below the fixed steps, so the shortfall account takes it all and nothing extra is kept). The page words each reason and does no money arithmetic. The settings page uses it whenever the draft has a keep step; the client-side `splitBonus` mirror cannot size one.
- **Seasonal bills (`active_months`, calculation v28).** A recurring item may name the months it runs in (stored as a comma-separated string such as `4,5,6,7,8,9,10,11`; NULL = every month; all twelve is stored as NULL). One enforcement point: `forecast_engine._matches_schedule` (so `_fires_on`, month base, card estimates, `_fires_in_month` matchers and the forecast walk all agree); it also restricts quarterly, yearly, weekly and biweekly items, and the season is judged on the bill's natural due date, so a weekend shift never moves a bill across a season edge. Places that kept their own schedule rule (`summary_generator._next_fire_date`, `reconciliation_helper._fires_this_month`, `bill_prompts`, `is_card_bill_in_month`) check `models.active_in_month` too. **Monthly-equivalent figures are per calendar month, not smoothed:** `monthly_equivalent(item, month)` is 0 in an off month and the normal figure in an active one; `/recurring/breakdown`, the contingency cut list and the scenario strip use the current month, and the contingency floor sums the next three calendar months. Scenario proposals do not carry a season yet.

## How the change history works

Change history answers "why did this number move?" It stores each headline figure as the surfaces showed it, then explains the difference between two readings in plain language. It never recomputes a past figure.

**What is recorded and when.** `record_snapshot` (services/metric_history.py) stores one `MetricSnapshot` (when, why, `CALC_VERSION`, the as-of date, and a `sources_json` record of the pending rows, plus the newest row ids, which are kept but no longer read, the figures were computed from) with one `MetricReading` per figure (key, label, value, and the figure's explain tree as JSON). Four triggers: `sync` (every bank sync, including Sync Now), `email` (the daily email), `manual` (`POST /history/snapshot`) and `calc_change` (recorded by `_scheduler_sweep`, which runs every 20 minutes and first fires about 20 minutes after boot, once per user whose latest snapshot predates the current `CALC_VERSION`). Outside `email`, a snapshot is skipped when the figures, receipts, sources and calc version equal the latest one. Snapshots older than 13 months (`RETENTION_DAYS`, 396 days) are deleted after each recording. `DELETE /history` clears the caller's own history only.

**The two tables.** `metric_snapshots` (one row per recording, times in naive UTC) and `metric_readings` (one row per figure per snapshot). Card payments are keyed `card_payment:<card id>`; every other figure has a fixed key.

**How a change is explained.** `changes_for` pairs consecutive readings of one figure and keeps pairs that moved by a cent or more. `explain_change` names the causes with a calculation change (quoting `CALC_CHANGELOG`) leading unconditionally when the rules changed, then a new-month note leading next when the readings crossed into a new month -- each is a complete top-level explanation, not an event competing on size, so both always lead. Every source event (pending or posted rows that arrived or went away, matched so a pending row that posted is not counted twice; a gone pending charge that posted as 2-4 rows on the same card or account whose amounts sum exactly to it is matched too, after exact matching and never for new pending charges; a posted row counts as new when its `created_at` falls after the earlier snapshot's `taken_at` and no later than the later one's, and its date is on or after the first day of the earlier snapshot's month, so an old-dated import is not blamed and reused row ids cannot mislead) is found regardless of branch and ranked by dollar size, largest first; when the readings did not cross a new month, the receipt lines whose amounts differ join that same ranked pool. A derived figure's inherited parent causes (which carry no dollar amount of their own) ride along in that pool too but trail behind every sized cause, since each is a substitute for one already-ranked line rather than its own top-level explanation. If nothing nameable differs, or a stored receipt or sources record cannot be read, the cause is "inputs changed". Every query is scoped to the caller's user id. A week or day figure's receipt has its parent figure as a row (`DERIVED_FROM`: Spendable this week from Left to Spend, Spendable today from Spendable this week, Safety Margin (this week) from Safety Margin, Safety Margin today from Safety Margin (this week)); where that row is the cause, the parent's own causes from the same two snapshots replace it (to three levels, never repeating a cause the figure already has, falling back to the row when the parent reading is missing), shown without amounts because they are in the parent's units. A split match only pairs posted rows with the pending amount's sign. Each change also carries a short `headline` (the first cause's head, or a line cause's amount-free short form such as "Apple Card added", plus " + N more") for the collapsed row, and a grouped cause carries its `head` and one `items` entry (name, amount) per row.

**The statement view.** `GET /history/{key}/statement?days=` (`statement_for`, services/metric_diff.py) lists the same changes as a statement: newest first, grouped by the server's local day, each row with the balance before and after, its source events (never the receipt-line causes) and the receipt math. `math_lines` signs a subtracted row negative, so each shown line's change (its new value minus its old, a missing side counting as zero) sums to the figure's overall change, and lists the changed child lines as parts (signed like their line; an informational child on one side only is not a part). `current_taken_at` is when the newest reading was stored. `days` (default 7, at most 400, the retention in days) counts days that had a change, not calendar days; `has_more` says an older day exists. The period runs from the oldest shown change's old value to the current value. A receipt that cannot be read leaves that row's math empty. It reads stored readings only, so no figure's meaning changes.

**The daily email.** `since_last_email` (services/metric_diff.py) compares today's readings, not yet stored, with the latest `email` snapshot and returns one line per figure that moved, the signed amount only ("−$400.00 since last email"; no causes, no merchant names); `generate_daily_summary` prints it under Spendable this week, Safety Margin (this week), the lowest-balance rows and the primary checking balance. The email snapshot is stored only after a send succeeds, and a failure building the lines sends the email without them.

**Keeping it honest.** `CALC_CHANGELOG` (services/calc_version.py) must gain a line with every `CALC_VERSION` bump, because change history quotes it when a figure moved because the rules did.

## Tracing a mismatch

When two places show different numbers for the same concept:

0. Open the figure's what-changed view (`GET /history/<figure key>`). If the figure moved between two recorded readings, it names the pending or posted rows, the receipt lines or the calculation change behind it; you may not need the steps below.
1. Name the figure and find its row in the provenance table. Note every surface listed.
2. Read the function in the "Function" column for each surface. If two surfaces use different functions, that is the bug; fix it by routing both through the shared primitive.
3. Take a WAL-safe copy of the live database. Never copy `data/budget.db` with `cp`, and never run the tool on the live file:
   `uv run --locked python -c "from backend.services.db_backup import backup_database; backup_database('data/budget.db', '/path/outside/repo/copy.db')"`
4. Compare the current tree with an earlier commit on that copy:
   `uv run --locked python scripts/calc_before_after.py --db /path/outside/repo/copy.db --user <id> --ref <git-ref>`
   It prints leftover, left to spend, safety margin, next-month minimum, lookahead minimum, each card's next payment, and the last full month's spend, from both trees, with deltas. It creates and removes its own temporary git worktree.
5. A nonzero row tells you which figure moved. Bisect `--ref` until the delta appears, then read that commit.
6. Delete the copy afterward. This repo is public: never paste real figures into code, docs, tests or commit messages.
7. If a calculation's meaning changed on purpose, bump `CALC_VERSION` and add a changelog line below.

## Rules for contributors and AI agents

- Never compute a money figure outside the shared layer (`backend/services`). Routers and the frontend display figures; they do not sum them.
- Before adding a figure, find its primitive in the provenance table. If it has none, add a row.
- `tests/test_calc_guard.py` fails on new money sums in routers and services; route the figure
  through the shared layer instead of widening its allowlist.
- Add a parity test for any new surface that shows an existing headline concept: it must return the identical value as every other surface, from one fixture.
- Record behavior changes in the decisions log and the calculation changelog; bump `CALC_VERSION` (`backend/services/calc_version.py`).
- Any change that moves a visible number runs `scripts/calc_before_after.py` on a `backup_database()` copy first, and the diff goes in the task or PR notes (synthetic figures only in public text).
- Use synthetic numbers in tests, docs and commit messages.

## Calculation changelog

Hand-bumped alongside `CALC_VERSION`. One line per version, newest last.

- v1: baseline after 2026-11-06 fixes.
- v2: one real-spending rule; refunds net everywhere; savings budget lines show money moved to savings
- v3: one pending freshness rule
- v4: one walk policy; weekend overrides
- v5: card-payment model shared by forecast and snapshot; scenario card bills in Safety Margin
- v6: one cushion for safety, risk and wish list
- v7: budget export reads the Budget page's actuals
- v8: subscription-fallback cards no longer double-count in Safety Margin; refunds match by lookback, not query window
- v9: risk banner skips locked statement-payment dips, like the 3-month low
- v10: net worth has one recipe; assets include account balances
- v11: Available to Spend rebuilt before budgets on the shared layer
- v12: Available to Spend counts balance-only cards like Left to Spend
- v13: a card payment credited but not yet in checking stays in the forecast until the debit lands
- v14: a monthly bill already paid earlier this month is no longer projected again later in the month; a weekend-1st bill shifted into the prior month still projects, or paid up to 3 days early
- v15: the Dashboard's lowest points now include a statement payment that is already locked in, matching the Forecast tab; Safety Margin still leaves it out
- v16: a one-off charged to a card no longer lowers the savings forecast; card bills are paid from checking only
- v17: Safety Margin now looks through the payment date of the card statement you are spending into, not just the end of next month, and its per-day figure spreads over the days until that statement closes
- v18: a card bill whose real charge already showed up on its card (pending or posted, up to 7 days early) counts as charged now: Safety Margin, Left to Spend and the Forecast tab's card estimate no longer count it a second time until its date, and an unlinked charge settles a bill by name only on a word that is not a billing platform (an Apple or Amazon charge no longer settles an unrelated Apple or Amazon bill), with the bill's entered statement amount used for the amount match
- v19: a card bill whose real charge posted to its card up to 7 days early now nets out of the weekly Spendable pacer's card spend at the charge's date instead of counting as discretionary until the bill's date; the subscription fallback and the next cycle's subscription projection no longer add a bill already pending or posted on its card, including one dated after the statement close; a card with no cycle estimate keeps an early-charged bill in its payoff (nothing else holds the charge), on the Safety Margin walk too
- v20: Safety Margin adds an early-charged card bill (its real charge already on its card, its own date still ahead) back as charged only once the lowest point falls on or after the card payment that holds that charge; a low before that payment keeps the bill subtracted, so the margin no longer reads high by the bill until its date (Left to Spend is unchanged)
- v21: Safety Margin finds the card payment that holds an early-charged card bill by the card (not its name) and by the charge's own statement, so a charge made before a statement closed is held by that statement's locked payoff and no longer reads the margin low by the bill; a posted early charge dated after the card's last balance refresh is not added back, since the card's balance does not hold it yet, unless it was entered by hand (that raises the balance directly); a pending early charge is never held by a closed statement's locked payoff, only by the next cycle estimate (Left to Spend is unchanged)
- v22: Safety Margin's floor now hides only a locked card payment, not the whole day: from a locked payoff through to the next income day each day counts as its balance with the locked payoff amounts added back, so a second card's estimate due the same day, and ordinary bills in that stretch, count again (a card already locked no longer hides another card's payment on its due date until that statement closes); the risk banner and weekly digest read the same floor, and the displayed lows are unchanged
- v23: Checking-level rule top-ups and sweeps are suggestions only; no number counts them until accepted as a planned transfer.
- v24: a pending card-payment debit that pays the previous statement (the card shows a matching payment credit, with no posted debit of its own, dated on or before the close of the statement `balance_due` holds) no longer reduces that statement's locked payment or the next estimate; it still comes off checking today.
- v25: a statement entered by hand after its close is no longer erased by a sync that still reports the previous statement: balance_due, its entry time and the due date stay until the provider reports the newer statement.
- v26: an entered statement amount on a card-paid bill now counts in that card's cycle estimate and subscription fallback (it already counted in Leftover and the card add-back), so the card payment moves by exactly the difference from the modelled amount.
- v27: a bonus allocation "keep" step holds back part of a landed bonus in checking: enough to cover the forecast's low from the payout until the next bonus into that account, plus the cushion, rounded up; the steps after it get what is left, and are cut further when needed so the money staying in checking rises by at least that need (or as close as the bonus allows).
- v28: a recurring bill can be seasonal (`active_months`, e.g. lawn care April to November): it never fires on a date outside its months, in the forecast, Left to Spend, card estimates, email, matchers and prompts alike. Per-month figures (the Recurring breakdown, the scenario strip) show an off month as 0, not a yearly average, and the contingency floor adds up the next three real months. Items without a season are unchanged.
- v29: planned transfers are now verified after every bank sync (the Plaid-only and manual syncs too, not only the 7am full sync), so a real transfer no longer double-counts with its plan until the next morning.
- v30: the three lowest-point explanations (Safety Margin's starting low, the 3-month low, the next-month low) are now a ladder of the forecast-walk entries behind the low (Money in, Bills, Card payments, Other planned, each item with its date, marked estimate until it posts) instead of one row, so the email's What changed names the exact items that moved a low. Explanation shape only; every value is unchanged.
