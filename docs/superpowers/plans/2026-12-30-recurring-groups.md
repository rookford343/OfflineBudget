# Recurring Category Groups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Let Dan mark top-level categories as Recurring groups; the Checking Expenses and Credit Card Charges lists show those as collapsible headers with backend-computed monthly totals.
**Architecture:** New `categories.recurring_group` flag (PATCH /categories/{id}); `/recurring/breakdown` emits `list_groups`; frontend renders grouped lists and a "Choose groups" checklist.
**Tech Stack:** FastAPI/SQLAlchemy/SQLite (uv), React/TS/TanStack Query (bun).
**Spec:** `docs/superpowers/specs/2026-12-30-recurring-groups-design.md`

## Global Constraints
- Group = top-level (parent_id null) expense category with `recurring_group == True`; an item belongs to the group of its category, or its category's parent.
- Only active `expense` items; list = "checking" when `card_id` is null, else "card" (same split as Recurring.tsx `checkingExpenses`/`ccCharges`).
- Group monthly = sum of the same `_monthly_equivalent(item, today.month)` used by `by_category`. No client-side money sums.
- Migration: `ALTER TABLE categories ADD COLUMN recurring_group BOOLEAN DEFAULT 0` appended to the idempotent list in `backend/database.py`. Never touch data/budget.db or frontend/dist in tests.
- Display only: no forecast/budget/email change. Masking in hidden-balances mode; both themes; fits 400px.
- Commit on main, no push, no real amounts in messages, end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Gates: `uv run --locked ruff check .`; `uv run --locked python -c "import backend.main, cli.budget"`; `cd backend && uv run --locked python -m pytest -q`; `cd frontend && bun run test`; `cd frontend && bunx vite build --outDir /private/tmp/claude-501/-Users-danford-Programming/fee227b1-d77f-4426-89c4-c98ff1a02245/scratchpad/dist-check --emptyOutDir`; `graphify update .`.

## Review Focus
1. Item on a child category whose parent is flagged → in parent's group; item on a flagged category that is itself a child → ignored (flag only counts on top-level).
2. Item with missing/foreign category → never grouped (stays in "everything else").
3. Same category spanning checking + card → two groups, each with only its own list's items and subtotal.
4. Unflagging a category → its items return to the due-day list immediately (breakdown + categories queries invalidated).
5. Collapsed headers keyboard-accessible; masked totals in hidden mode.

---

### Task 1: Backend flag + `list_groups`
**Files:** `backend/models.py`, `backend/database.py`, `backend/schemas.py` (CategoryUpdate/CategoryOut + new `RecurringListGroup`), `backend/routers/categories.py` (PATCH accepts it; reject on non-top-level → 400), `backend/routers/recurring.py` (`get_breakdown`), tests `backend/tests/test_recurring_groups.py` (+ calc_guard allowlist only if its test demands it).
**Produces:** `CategoryOut.recurring_group: bool`; `PATCH /categories/{id} {"recurring_group": bool}`; `RecurringBreakdown.list_groups: list[RecurringListGroup{list: Literal["checking","card"], category_id: int, name: str, monthly: Decimal, item_ids: list[int]}]` ordered by list ("checking" first) then monthly desc; groups with zero items omitted.
- [ ] Failing tests: `test_patch_sets_recurring_group`, `test_patch_recurring_group_on_child_rejected`, `test_list_groups_rolls_child_into_flagged_parent`, `test_list_groups_split_by_checking_and_card`, `test_list_groups_monthly_matches_by_category` (yearly item = amount/12), `test_unflagged_and_uncategorized_not_grouped`, `test_inactive_income_and_card_payments_excluded`, `test_list_groups_owner_scoped`.
- [ ] Implement; full suite green; commit `feat(recurring): category group flag and per-list group totals`.

### Task 2: Grouped lists + "Choose groups"
**Files:** `frontend/src/pages/Recurring.tsx` (extend `MonthlyFirstList` with a `groups` prop; header button), new `frontend/src/components/RecurringGroupPicker.tsx`, pure helper `frontend/src/lib/recurringGroups.ts` + `.test.ts`, `frontend/src/api/index.ts` (category patch already exists? reuse; add field), `docs/USER_GUIDE.md` Recurring section.
**Consumes:** Task 1 `list_groups`, `recurring_group`.
- [ ] Failing bun tests for `splitGrouped(items, listGroups, list) -> { groups: {category_id, name, monthly, items}[], rest: items[] }` (preserves backend group order; items in group keep due-day order; items not in any group go to `rest`).
- [ ] Implement: "Choose groups" button near the list headings opens a checklist (top-level expense categories, checkbox per category, PATCH on toggle, invalidates `categories` + `recurring-breakdown`). Group header = button with chevron, name, "N items", masked `$X/mo` from backend, aria-expanded, collapsed by default; expanded shows `ItemRow`s. "Everything else" divider only when ≥1 group in that list. Empty-state unchanged.
- [ ] Gates pass; commit `feat(recurring): collapsible category groups on the Recurring lists`.
