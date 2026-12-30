# Purchase Dates + Quiet-Day Analysis Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Put Daily-tab spending on the day the purchase happened (not the bank's posting day), backfill past Plaid rows, and add a "When you spend less" analysis.
**Architecture:** New nullable `purchase_date` column on `transactions` and `credit_card_transactions`, filled by bank syncs; `date` (posting date) is untouched and still drives every money calculation. A one-off backfill script fills Plaid rows from `/transactions/get`. Daily-tab views read `purchase_date or date`.
**Tech Stack:** FastAPI/SQLAlchemy/SQLite (uv), React/TS (bun).
**Spec:** Dan approved in conversation 2026-12-30: "add a purchase date next to the posting date … every bill, statement and forecast calculation keeps using the dates it does today … Daily calendar and the 'when you spend' analysis use purchase dates (falling back to the posting date) … add 'When you spend less': lightest weekdays and stretches of the month, plus no-spend day count." Evidence: 2026 Plaid card rows have 0 Saturdays and an inflated Sunday; CSV-imported rows have normal Saturdays.

## Global Constraints
- `date` (posting date) semantics and every existing money calculation stay byte-identical. `classified_rows` signature/behavior unchanged except that loaded rows now carry `purchase_date`.
- Purchase-date basis applies ONLY to: `/spending/daily`, `/spending/daily-patterns`, and `/spending/transactions` when called with new `by_purchase_date=true`. `/spending/monthly`, pace line, insights, history, budgets, forecast, emails stay on posting date.
- Effective day = `purchase_date or date`. When querying a purchase-date range [start, end], fetch posted rows in [start, end + 10 days] and filter by effective day (a purchase never posts before it happens; 10-day lag cap).
- Plaid: `purchase_date = authorized_date` (None if absent). SimpleFIN: `purchase_date` = local date of `transacted_at` when present on a posted record, else None. CSV/manual: None.
- Migration: `ALTER TABLE ... ADD COLUMN purchase_date DATE` appended to the existing list in `backend/database.py` (idempotent like the others). Never touch data/budget.db in tests.
- Context only for analysis; calc_guard/moneyGuard rules apply. Masking, both themes, readable palette (`frontend/src/lib/spendingChartTheme.ts`), 400px.
- Commit on main, no push, no real amounts in messages, end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Gates: `uv run --locked ruff check .`; `uv run --locked python -c "import backend.main, cli.budget"`; `cd backend && uv run --locked python -m pytest -q`; frontend `cd frontend && bun run test` + scratch `bunx vite build --outDir /private/tmp/claude-501/-Users-danford-Programming/fee227b1-d77f-4426-89c4-c98ff1a02245/scratchpad/dist-check --emptyOutDir`; `graphify update .`.

## Review Focus
1. Month boundaries: a purchase on the 31st posted on the 2nd appears on the 31st in the calendar.
2. A row with purchase_date AFTER its posting date (bad data) → use posting date (effective = min(purchase_date, date)).
3. Re-sync / `_apply_modified` keeps purchase_date current; user-edited rows untouched.
4. Backfill never overwrites a non-null purchase_date, only touches `plaid:`-id rows of that user, dry-run writes nothing.
5. Flag-off parity for every existing endpoint.

---

### Task 1: purchase_date column, sync capture, purchase-date basis for Daily endpoints
**Files:** `backend/models.py`, `backend/database.py`, `backend/services/plaid_sync_service.py` (import + `_apply_modified`), `backend/services/bank_sync_service.py` + `backend/services/simplefin_client.py` (carry transacted_at), `backend/services/spending_variable.py` or `spending_insights.py` (effective-day helper `effective_day(row) -> date` = min(purchase_date, date) if purchase_date else date), `backend/routers/spending.py` (`/daily`, `/daily-patterns`, `/transactions?by_purchase_date=`), tests `backend/tests/test_purchase_date.py`.
- [ ] Failing tests: `test_plaid_import_sets_purchase_date_from_authorized_date`, `test_plaid_modified_updates_purchase_date`, `test_simplefin_posted_sets_purchase_date_from_transacted_at`, `test_csv_rows_have_no_purchase_date`, `test_daily_uses_purchase_date` (posted Mon, bought Sat → Saturday bucket), `test_daily_month_boundary_purchase_31st_posted_2nd`, `test_purchase_after_posting_falls_back`, `test_patterns_saturday_counted_by_purchase_date`, `test_transactions_by_purchase_date_flag` (+ default unchanged), `test_monthly_still_posting_date` (parity).
- [ ] Implement, full suite green, commit `feat(spending): record purchase dates and use them for the Daily view`.

### Task 2: one-off Plaid backfill script
**Files:** Create `scripts/backfill_purchase_dates.py` (uv run; `--dry-run` default ON, `--apply` to write; per Plaid connection: `/transactions/get` paginated over [earliest plaid-row posting date − 10d, today] via a new `plaid_client.get_transactions(access_token, start, end, *, transport=None) -> list[PlaidTransaction]` (count 500, offset paging); map `plaid:<id>` → authorized_date; update only rows with NULL purchase_date; prints counts only, never amounts/merchants). Test `backend/tests/test_backfill_purchase_dates.py` with an httpx MockTransport.
- [ ] Failing tests: dry-run writes nothing; apply fills only NULLs on that user's plaid rows; pagination covers total_transactions; non-plaid rows untouched; missing authorized_date leaves NULL; Plaid error → non-zero exit, no partial commit.
- [ ] Implement, gates, commit `feat(sync): backfill purchase dates from Plaid history`. Do NOT run against data/budget.db (controller runs it after deploy + backup).

### Task 3: "When you spend less" + purchase-date labels
**Files:** backend `daily_patterns` adds `no_spend_days: int` (days in window with effective-day total ≤ 0), `month_parts[].avg_spend: Decimal` (avg daily spend per bucket, zeros incl.), `quiet_weekdays: list[int]` (2 weekdays with lowest avg_spend); frontend `DailyPatterns.tsx` adds a "When you spend less" block (headline helper `quietHeadline(...)` e.g. "Thursdays are your lightest days — about $X on an average Thursday", masked; lightest stretch of the month by avg_spend; "N no-spend days in the last 12 months"), calendar caption "by purchase date", day list uses `by_purchase_date=true`. Update `docs/USER_GUIDE.md` (purchase vs posting date, older CSV rows already use the statement's transaction date).
- [ ] Failing backend + bun tests first; implement; gates; commit `feat(spending): quiet-day analysis and purchase-date labels`.
