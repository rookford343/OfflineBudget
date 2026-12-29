# Amazon Order History Import Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Import each household member's Amazon "Request Your Data" order export as context, match shipments to Amazon card/checking charges for coverage, and show an Amazon-only breakdown on the Spending page, without changing any budget number.

**Architecture:** New `amazon_*` tables and a self-contained `backend/services/amazon/` package (parse → type → match → summarize) behind a new `backend/routers/amazon.py`. Import mirrors the existing `/imports/preview` + `/imports/confirm` pattern (preview returns parsed rows, confirm posts them back). Frontend adds an Amazon source to `Import.tsx`, an Amazon tab to `Spending.tsx`, and an Amazon data section in Settings.

**Tech Stack:** FastAPI, SQLAlchemy, SQLite (migrations in `backend/database.py`), stdlib `zipfile`/`csv`/`Decimal`; React + TanStack Query + Recharts; pytest, bun test.

**Spec:** `docs/superpowers/specs/2026-12-29-amazon-orders-design.md`

## Global Constraints

- Context only: no change to any budget, forecast, Safety Margin, Left to Spend, email, or card/checking transaction row. No CALC_VERSION bump.
- Amazon scope = online store orders only. Charge patterns (case-insensitive) in one constant `AMAZON_RETAIL_PATTERNS = ("AMAZON", "AMZN MKTP", "AMZN.COM", "AMAZON.COM")` with exclusions `AMAZON_EXCLUDE_PATTERNS = ("WHOLE FOODS", "WHOLEFDS", "PRIME VIDEO", "AMAZON PRIME", "KINDLE", "AUDIBLE", "AMZN DIGITAL")`.
- Not stored: shipping/billing addresses, gift messages/sender/recipient, tracking numbers, serial numbers.
- Upload safety: ZIP read in memory only (never extracted), member names never used as paths; caps: upload ≤ 50 MB, ≤ 200 ZIP members, each member's uncompressed size ≤ 100 MB and compression ratio ≤ 100:1, ≤ 200,000 CSV rows. Each refusal tested in `backend/tests/test_security_regressions.py`.
- Every endpoint scoped to `get_current_user`; member/import/item ids from the client must belong to the user (404 otherwise).
- Python via `uv run --locked`; frontend via bun. Invented data only in tests (public repo). Commit on `main`. Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- `.githooks/pre-commit` blocks `.zip` and `Retail.Order*` filenames outside tests/fixtures.
- Hidden-balance mask respected on all new money text (use the Spending page's existing masking helper).

## Review Focus

- Real exports vary column names/casing and include extra columns → header matching is case/space-insensitive with known aliases; unknown extras ignored; missing required column → 422 naming the column. (Task 2 test `test_header_aliases_and_missing_column`.)
- Re-importing the same file, or an overlapping newer export → zero duplicates; an item imported as unshipped then shipped updates in place. (Task 5 test `test_reimport_is_idempotent_and_updates_unshipped`.)
- One card charge paying several shipments, and a shipment paid partly by gift card → the first matches via the 2–4 subset fallback, the second stays unmatched without stealing another charge. (Task 3 tests.)
- Wrong person picked on import → reassign moves every item/refund of that import; deleting a member with Amazon data is refused with a clear message. (Task 5 test `test_reassign_and_member_delete_guard`.)
- Months with only refunds, or a person with no imports → tab renders zeros, no crash, coverage shows the unmatched charges. (Task 6 test `test_summary_refund_only_month_and_empty_member`.)

---

### Task 1: Data model and migration

**Files:**
- Modify: `backend/models.py` (new classes after `HouseholdMember`), `backend/database.py` (table creation is via `create_all`; add any needed indexes in the migration list), `.githooks/pre-commit:11` (add `zip` to the extension list and a `Retail\.Order` name match)
- Test: `backend/tests/test_amazon_models.py`

**Interfaces:**
- Produces (SQLAlchemy models, all with `user_id` FK users.id):
  - `AmazonImport(id, user_id, member_id→household_members.id, imported_at, file_kind: str("zip"|"csv"), rows_read, rows_added, rows_updated, rows_skipped)`
  - `AmazonOrderItem(id, user_id, member_id, import_id→amazon_imports.id ON DELETE CASCADE, order_id: str(32), line_no: int, order_date: date, ship_date: date|None, asin: str(16)|None, product_name: str(512), quantity: int, item_total: Numeric(14,2), payment_last4: str(4)|None, item_category_id→categories.id|None, matched_card_txn_id→credit_card_transactions.id|None, matched_txn_id→transactions.id|None, charge_date: date|None)`; `UniqueConstraint(user_id, member_id, order_id, line_no)`
  - `AmazonRefund(id, user_id, member_id, import_id (cascade), order_id, asin|None, amount: Numeric(14,2) positive, refund_date: date, matched_card_txn_id|None)`; `UniqueConstraint(user_id, member_id, order_id, asin, refund_date, amount)`
  - `AmazonTypeRule(id, user_id, keyword: str(64), category_id)`; unique (user_id, keyword)
  - `AmazonAsinType(id, user_id, asin, category_id)`; unique (user_id, asin)

- [ ] **Step 1: Write failing tests** `test_tables_exist_and_dedupe_constraint` (insert two `AmazonOrderItem` with same (user, member, order_id, line_no) → IntegrityError) and `test_import_delete_cascades_items_and_refunds`.
- [ ] **Step 2: Run** `cd backend && uv run --locked python -m pytest tests/test_amazon_models.py -q` → FAIL (ImportError).
- [ ] **Step 3: Add the models.** Enable SQLite FK cascade the way existing cascades in models.py do (follow the `ondelete="CASCADE"` + relationship `cascade="all, delete-orphan"` pattern used by BonusPlan).
- [ ] **Step 4: Edit `.githooks/pre-commit`** blocked regex to `\.(csv|xlsx|xls|ofx|qfx|zip)$|\.db$|\.sqlite|Retail\.Order`.
- [ ] **Step 5: Run** the test file → PASS.
- [ ] **Step 6: Commit** `feat: Amazon order history tables`.

### Task 2: Export parser with upload safety

**Files:**
- Create: `backend/services/amazon/__init__.py`, `backend/services/amazon/parse.py`
- Test: `backend/tests/test_amazon_parse.py`, `backend/tests/test_security_regressions.py` (append)

**Interfaces:**
- Produces:
  - `class AmazonParseError(ValueError)` (message safe to show the user; never echoes file paths).
  - `@dataclass(frozen=True) ParsedItem(order_id: str, line_no: int, order_date: date, ship_date: date | None, asin: str | None, product_name: str, quantity: int, item_total: Decimal, payment_last4: str | None, cancelled: bool)`
  - `@dataclass(frozen=True) ParsedRefund(order_id: str, asin: str | None, amount: Decimal, refund_date: date)`
  - `@dataclass(frozen=True) ParseMeta(file_kind: str ("zip"|"csv"), rows_read: int, rows_skipped: int)`
  - `parse_export(content: bytes, filename: str) -> tuple[list[ParsedItem], list[ParsedRefund], ParseMeta]` — items (cancelled dropped), refunds, meta.

- [ ] **Step 1: Write failing tests** (all with invented rows built in the test):
  - `test_parses_order_history_csv`: two rows of order `111-0000001-0000001`, totals `"$12.34"` and `"5.00"` → two items, `item_total == Decimal("12.34")`, `line_no` 0 and 1, `payment_last4 == "1234"` from `"Visa - 1234"`.
  - `test_ship_date_blank_or_not_available_is_none`.
  - `test_cancelled_rows_dropped` (Order Status `Cancelled`).
  - `test_header_aliases_and_missing_column`: headers in different order/case/extra spaces parse; a file without `Order ID` raises `AmazonParseError` mentioning "Order ID".
  - `test_zip_finds_order_and_returns_members`: ZIP with `Retail.OrderHistory.1/Retail.OrderHistory.1.csv` and `Retail.CustomerReturns.1.1/Retail.CustomerReturns.1.1.csv` → items and refunds.
  - `test_addresses_not_retained`: ParsedItem has no address/gift/tracking fields (assert `dataclasses.fields` names).
  - Security (append to test_security_regressions.py): `test_amazon_zip_bomb_refused` (member ratio > 100:1 → AmazonParseError), `test_amazon_zip_member_count_cap`, `test_amazon_zip_traversal_names_ignored` (member `../../etc/x.csv` is never opened as a path; parse doesn't touch disk — assert by monkeypatching `builtins.open` to raise), `test_amazon_row_cap`, `test_amazon_upload_size_cap` (handled in router; can live in Task 5 if simpler — keep the test name).
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.** Required columns (normalized lower, spaces collapsed): `order id`, `order date`, `product name`, `total owed` (alias `item total`, `shipment item subtotal` + `shipment item subtotal tax` summed when `total owed` is absent), `quantity`. Optional: `ship date`, `asin`, `payment instrument type`, `order status`. Refunds columns: `order id`, `asin`, `refund amount` (alias `amount refunded`), `refund date` (alias `creation date`). Dates: ISO timestamps or `MM/DD/YYYY`; `Not Available` → None. Money: strip `$`, commas; Decimal; a row that fails to parse is skipped and counted in `ParseMeta.rows_skipped`. `line_no` = index of the row within its order_id in file order. Use `zipfile.ZipFile(io.BytesIO(content))`, check `info.file_size` and `file_size / max(compress_size,1)` before `zf.read(info)`; match members by basename prefix `Retail.OrderHistory` / `Retail.CustomerReturns` / `Retail.OrdersReturned`. Decode `utf-8-sig`.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: parse Amazon order export safely`.

### Task 3: Amazon charge detection and shipment matching

**Files:**
- Create: `backend/services/amazon/match.py`
- Test: `backend/tests/test_amazon_match.py`

**Interfaces:**
- Consumes: models from Task 1.
- Produces:
  - `AMAZON_RETAIL_PATTERNS`, `AMAZON_EXCLUDE_PATTERNS` (values in Global Constraints); `is_amazon_retail(text: str | None) -> bool`.
  - `amazon_charges(db, user_id: int, start: date, end: date) -> list[Charge]` where `@dataclass Charge(kind: Literal["card","checking"], id: int, date: date, amount: Decimal (positive = spend, negative = credit), last4: str | None)`; card txns via `merchant`/`description`, checking `Transaction` rows (amount negative = spend → normalize).
  - `rematch(db, user_id: int, member_id: int | None = None) -> MatchStats` with `@dataclass MatchStats(matched_shipments: int, unmatched_shipments: int, matched_refunds: int)`; clears and recomputes `matched_card_txn_id` / `matched_txn_id` / `charge_date` on items (and refunds) for the user (or one member), never touching charge rows.

- [ ] **Step 1: Write failing tests:**
  - `test_is_amazon_retail`: True for `"AMZN Mktp US*2X4AB"`, `"Amazon.com*1A2B3"`; False for `"WHOLEFDS MKT 123"`, `"Prime Video*AB"`, `"Kindle Svcs"`, `"Audible"`.
  - `test_one_to_one_match_within_window`: shipment (2 items 10.00 + 5.50, ship 2026-03-10) ↔ card charge 15.50 on 2026-03-12 → both items `matched_card_txn_id` set, `charge_date == date(2026,3,12)`.
  - `test_outside_window_or_amount_off_by_two_cents_unmatched` (charge on 03-14 → unmatched; 15.52 → unmatched; 15.51 → matched).
  - `test_prefers_last4`: two equal charges same day on cards with last_four "1111" and "2222", item payment_last4 "2222" → matches the 2222 card.
  - `test_each_charge_used_once`: two identical shipments, one charge → exactly one matched.
  - `test_subset_fallback_two_shipments_one_charge`: shipments 20.00 and 7.25 same member same day, charge 27.25 → both matched to it.
  - `test_gift_card_shipment_stays_unmatched_without_stealing`: shipment 30.00, charges 30.00 (already consumed by an exact one-to-one) → second 30.00 shipment unmatched.
  - `test_refund_matches_card_credit`: refund 8.00 on 04-02 ↔ card amount −8.00 on 04-03.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.** Window: charge date in [ship_date − 1, ship_date + 3] (ship_date None → order_date). Pass 1 one-to-one in shipment ship-date order, tolerance $0.01, tie-break last4 match then nearest date then lowest id. Pass 2 for still-unmatched charges: same member, shipments within the window, combinations of size 2..4 among at most 12 candidates (itertools.combinations; cap keeps it bounded), first exact sum wins. Refunds: one-to-one vs negative card/checking amounts, window [refund_date − 2, refund_date + 5].
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: match Amazon shipments to card charges for coverage`.

### Task 4: Item types

**Files:**
- Create: `backend/services/amazon/types.py`
- Test: `backend/tests/test_amazon_types.py`

**Interfaces:**
- Produces:
  - `assign_types(db, user_id: int, items: list[models.AmazonOrderItem]) -> None` — sets `item_category_id` for items whose value is None: ASIN memory first, then the longest matching keyword rule (case-insensitive substring of product_name), else None (Uncategorized).
  - `set_item_type(db, user_id: int, item_id: int, category_id: int | None, remember: bool = True) -> int` — sets that item; when `remember` and the item has an ASIN, upserts `AmazonAsinType` and re-types all the user's items with that ASIN; returns count changed.
  - `seed_default_rules(db, user_id: int) -> None` — idempotent; only creates rules whose category name exists for the user. Seed map (keyword → category name): `diaper|wipes|formula|baby` → "Necessities"; `paper towel|toilet paper|detergent|trash bag|dish` → "Necessities"; `book|kindle edition|paperback|hardcover` → "Entertainment"; `vitamin|supplement|ibuprofen|bandage` → "Health"; `dog|cat|pet` → "Necessities". Category names resolved by exact name, skipped if absent.

- [ ] **Step 1: Write failing tests:** `test_asin_memory_beats_rules`, `test_longest_keyword_wins`, `test_unknown_stays_none`, `test_set_item_type_remembers_and_propagates` (3 items same ASIN → all changed, returns 3), `test_set_item_type_rejects_foreign_category` (category of another user → raises `LookupError`, router maps to 404), `test_seed_is_idempotent_and_skips_missing_categories`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: Amazon item types from rules and remembered products`.

### Task 5: Amazon router (import, history, types, rules)

**Files:**
- Create: `backend/routers/amazon.py`; register in `backend/main.py` next to `imports`
- Modify: `backend/schemas.py` (Amazon schemas), `backend/routers/household_members.py:59-80` (delete guard)
- Test: `backend/tests/test_amazon_router.py`, `backend/tests/test_security_regressions.py` (append)

**Interfaces:**
- Consumes: `parse_export`, `assign_types`, `seed_default_rules`, `rematch`, `set_item_type`.
- Produces (prefix `/amazon`, all auth'd):
  - `POST /amazon/preview` (multipart: `file`, `member_id`) → `AmazonPreviewOut{file_kind, items: list[AmazonItemIn], refunds: list[AmazonRefundIn], stats{orders, items, refunds, new_items, existing_items, first_date, last_date, total}}`. 413 if upload > 50 MB (read with a bounded loop, not `file.read()` unbounded); 422 on `AmazonParseError` with its message.
  - `POST /amazon/confirm` body `AmazonConfirmIn{member_id, since: date | None, items, refunds}` → `AmazonImportOut{id, member_id, member_name, imported_at, rows_added, rows_updated, rows_skipped, matched_shipments, unmatched_shipments}`. Upsert on (user, member, order_id, line_no): existing row with `ship_date` None gets ship_date/asin/total updated (rows_updated); identical existing → skipped. `since` filters items with `order_date < since − 30 days`. Then `seed_default_rules` (first import only), `assign_types`, `rematch(member)`.
  - `GET /amazon/imports` → `list[AmazonImportOut]`; `PATCH /amazon/imports/{id}` body `{member_id}` (reassign items + refunds); `DELETE /amazon/imports/{id}`; `POST /amazon/rematch`.
  - `PATCH /amazon/items/{id}` body `{category_id: int | None, remember: bool = True}` → `{changed: int}`.
  - `GET/POST/DELETE /amazon/rules` (`{id, keyword, category_id}`); keyword 1–64 chars.
  - `GET /amazon/last-import?member_id=` → `{order_date: date | None}` for the "since last import" default.
- Household delete guard: deleting a member referenced by any `AmazonImport` → 409 "Delete this person's Amazon imports first (Settings → Amazon data)."

- [ ] **Step 1: Write failing tests:** `test_preview_then_confirm_roundtrip` (invented CSV → preview stats → confirm → GET imports shows it), `test_reimport_is_idempotent_and_updates_unshipped`, `test_since_filter_keeps_30_day_overlap`, `test_reassign_and_member_delete_guard`, `test_item_type_patch_and_rules_crud`. Security: `test_amazon_foreign_member_import_item_rule_ids_404` (every endpoint with another user's ids), `test_amazon_upload_size_cap` (51 MB → 413), `test_amazon_preview_error_does_not_echo_paths`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: Amazon import, history and item type endpoints`.

### Task 6: Amazon spending summary endpoint

**Files:**
- Create: `backend/services/amazon/summary.py`; add route to `backend/routers/amazon.py`
- Modify: `backend/schemas.py`
- Test: `backend/tests/test_amazon_summary.py`

**Interfaces:**
- Produces: `GET /amazon/summary?start=&end=` → `AmazonSummaryOut`:
  - `months: list[{month: "YYYY-MM", total, refunds, by_member: list[{member_id, name, total}], by_type: list[{category_id | None, name ("Uncategorized" if None), color, total}]}]`
  - `members: list[{member_id, name, total, monthly_average, last_import_date | None}]`
  - `coverage: {amazon_charges_total, explained_total, percent, unmatched: list[{kind, id, date, amount, description}]}` (charges via `amazon_charges`, excludes credits from the denominator; explained = sum of charges matched by any item)
  - `items(month)`: separate `GET /amazon/items?month=YYYY-MM&member_id=&category_id=` → `list[{id, member_name, order_date, charge_date, product_name, quantity, item_total, category_id, category_name, asin}]` sorted by item_total desc, limit 500.
- Month of an item = `charge_date or ship_date or order_date`; refunds counted in `refund_date`'s month as negative and reported in `refunds`. `monthly_average` over full months in range (reuse `monthly_averages` helper from `routers/spending.py` if it fits).

- [ ] **Step 1: Write failing tests:** `test_month_uses_charge_then_ship_then_order_date`, `test_refunds_net_in_refund_month`, `test_by_member_and_by_type_totals_add_up_to_month_total`, `test_coverage_excludes_whole_foods_and_prime`, `test_summary_refund_only_month_and_empty_member`, `test_items_endpoint_filters_and_owner_scoped`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: Amazon spending summary`.

### Task 7: Import page Amazon source with instructions

**Files:**
- Create: `frontend/src/components/AmazonImport.tsx`, `frontend/src/lib/amazonImport.ts` (pure helpers), `frontend/src/lib/amazonImport.test.ts`
- Modify: `frontend/src/pages/Import.tsx:10,58` (`SourceTab = "checking" | "card" | "amazon"`; render `<AmazonImport />` when amazon), `frontend/src/api/index.ts` (`amazonApi` with every Task 5/6 endpoint)

**Interfaces:**
- Consumes: Task 5 endpoints.
- Produces: `amazonApi.{preview(file, memberId), confirm(body), imports(), reassign(id, memberId), remove(id), rematch(), lastImport(memberId), setItemType(id, categoryId, remember), rules(), addRule(r), removeRule(id), summary(start, end), items(params)}`; helper `defaultSince(lastOrderDate: string | null): string | null` (returns lastOrderDate as-is; server applies the 30-day overlap) and `previewSentence(stats): string`.

UI (exact copy for the instructions panel, collapsible, open by default until the first import):
1. "Sign in to **your own** Amazon account and open Account & Lists → **Request Your Data**."
2. "Choose **Your Orders**, submit, and confirm the email Amazon sends."
3. "When Amazon emails that your data is ready (usually a few hours to a few days), download the ZIP."
4. "Come back here, pick whose account it is, and upload the ZIP (or the Retail.OrderHistory CSV inside it)."
5. "Repeat for each person. Re-import every month or two — orders already imported are skipped."
Footer line: "The file is read on this computer only. Addresses, gift messages and tracking numbers are not saved."

Options: Whose account (household members select + "+ Add person" using the existing household members API), Orders to import ("Only new since last import" default when a previous import exists, else "Everything"), file input accepting `.zip,.csv`. Preview card: "N orders, M items, $T from DATE to DATE — K new, J already imported." Confirm button "Import"; result: "Imported K items. Matched S shipments to card charges; U not matched yet."

- [ ] **Step 1: Write failing vitest** for `previewSentence` and `defaultSince`.
- [ ] **Step 2: Run** `cd frontend && bun run test src/lib/amazonImport.test.ts` → FAIL.
- [ ] **Step 3: Implement helpers, api, component, tab.**
- [ ] **Step 4: Run** tests → PASS; `bunx vite build --outDir /private/tmp/claude-501/-Users-danford-Programming/fee227b1-d77f-4426-89c4-c98ff1a02245/scratchpad/dist-check --emptyOutDir` succeeds.
- [ ] **Step 5: Commit** `feat: Amazon source on the Import page`.

### Task 8: Spending → Amazon tab

**Files:**
- Create: `frontend/src/pages/spending/AmazonTab.tsx`, `frontend/src/lib/amazonSummary.ts`, `frontend/src/lib/amazonSummary.test.ts`
- Modify: `frontend/src/pages/Spending.tsx:59` (add `"amazon"` to the tab union and tab bar; uses the page's existing start/end range)

**Interfaces:**
- Consumes: `amazonApi.summary`, `amazonApi.items`, `amazonApi.setItemType`, `amazonApi.rules/addRule/removeRule`.
- Produces: helper `stackRows(summary, mode: "member" | "type")` → Recharts rows `{month, [key]: number}` plus `keys: {key, label, color}[]` (member colors from a fixed palette by member order).

Content: stacked monthly bars (toggle **By person** / **By item type**); per-person cards (total, avg/mo, "last import: DATE" or "No import yet — see Import → Amazon"); coverage line "Imported orders explain $X of $Y in Amazon charges (Z%)" with an expandable unmatched-charges list; clicking a bar opens that month's item list (filters: person, item type) where each row's type is an inline category select (calls `setItemType` with remember=true, then invalidates summary/items queries); a "Item type rules" panel listing keyword → category with add/remove. Empty state when no imports: a link to Import → Amazon. Money text through the page's existing mask helper.

- [ ] **Step 1: Write failing vitest** for `stackRows` (both modes; month with only refunds yields zeros; keys stable across months).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** tests + vite build to temp dir → PASS.
- [ ] **Step 5: Commit** `feat: Amazon tab on Spending`.

### Task 9: Settings → Amazon data, docs

**Files:**
- Create: `frontend/src/pages/settings/AmazonDataSection.tsx`; mount in the settings tab that holds HouseholdTab (same tab, below household members)
- Modify: `docs/PRIVACY.md`, `docs/USER_GUIDE.md`, `docs/architecture.md` (one section: Amazon context data is never an input to money calculations; list tables and matching rule)
- Test: `backend/tests/test_amazon_router.py` (already covers endpoints); add `frontend/src/lib/amazonImport.test.ts` case if a helper is added

Content: import history table (person, imported date, items added, matched %) with **Change person** (select → `reassign`) and **Delete** (inline confirm, no `confirm()`), plus **Re-match all** button. PRIVACY.md: what's stored (order id, dates, product name, ASIN, quantity, amount, card last 4, person), what's not, that nothing leaves the machine, how to delete. USER_GUIDE.md: the five instruction steps and the Amazon tab.

- [ ] **Step 1: Implement section and docs.**
- [ ] **Step 2: Run full gates:** `uv run --locked ruff check .`; `uv run --locked python -c "import backend.main, cli.budget"`; `cd backend && uv run --locked python -m pytest -q --cov` (coverage floor passes); `cd frontend && bun run test`; vite build to temp dir; `graphify update .`.
- [ ] **Step 3: Commit** `feat: Amazon data settings and docs`.
