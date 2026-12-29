# Amazon order history: context import

Date: 2026-12-29 · Status: draft for approval

## Intent

Amazon is one of the household's biggest spending lines, but in the app it is an opaque blob: hundreds of "AMAZON" card charges a year with no idea what was bought or by whom. The user wants that context: what is being spent on Amazon each month, on what kinds of things, and by which household member. Each adult has their own Amazon account, so "by whom" can be exact.

## Goals

- Step-by-step in-app instructions for Amazon's "Request Your Data" export (one per person).
- A new **Amazon** source on the Import page: upload the export, choose whose account it is, preview, import.
- Imported orders and items are stored locally, deduplicated on re-import, and matched to the card charges they paid for where possible.
- A new **Amazon** tab on the Spending page: monthly spend by person, by item type, top items, and how much of the card's Amazon charges are explained by imported orders.

## Non-goals

- Changing any budget number. Amazon data is context only: no re-categorizing card transactions, no effect on Safety Margin, Left to Spend, forecast, emails, or budgets. (Splitting charges by item may come later as a separate, opt-in feature.)
- Logging into Amazon, scraping, or any automated pull. The user downloads the export by hand.
- Digital orders (Kindle, Prime Video) and Subscribe & Save management in this version, beyond whatever appears in the retail order file.

## Anti-goals

- Amazon data silently changing money calculations.
- Storing more personal data than needed (shipping/billing addresses, gift messages, tracking numbers stay out).
- Real export files ever reaching git (the repo is public).

## Constraints

- Offline / zero-trust: the file is parsed on the Mac; nothing is sent anywhere.
- The upload is untrusted input: ZIP handled in memory (no extraction to disk), member names never used as paths, caps on compressed size, per-member uncompressed size, and member count (zip-bomb guard); CSV row cap; values rendered as text (no formula/HTML execution). Each refusal gets a test in `backend/tests/test_security_regressions.py`.
- Existing stack: FastAPI + SQLite (new tables via the repo's migration pattern in `backend/database.py`), React/Vite frontend. `.githooks/pre-commit` bank-data patterns extended to block Amazon export filenames (`Retail.OrderHistory*`, `Retail.OrdersReturned*`).
- `docs/PRIVACY.md`, `docs/USER_GUIDE.md` updated.

## Approaches considered

1. **Context only (chosen).** Orders/items in their own tables, matched to card charges for coverage, never touching budget math. Lowest risk: a bad match can't distort the numbers the user relies on.
2. **Split the charges.** Re-categorize each Amazon card charge by its items. More accurate budget categories, but Amazon bills per shipment, so matching errors would leak into real money numbers.
3. **Context now, opt-in split later.** Option 1 plus a future per-charge "apply item categories" action. Left as possible future work.

## Design

### Instructions (Import page, Amazon source)

A collapsible "How to get your Amazon export" panel:
1. Sign in to your own Amazon account → Account & Lists → "Request Your Data" (Privacy Central).
2. Choose **Your Orders**, submit, confirm the email Amazon sends.
3. Wait for the "your data is ready" email (hours to a few days), download the ZIP.
4. Come back here, choose whose account it is, and upload the ZIP (or the `Retail.OrderHistory` CSV inside it).
5. Repeat for each person; re-import every month or two — duplicates are skipped.

### Import flow

- New third source on the Import page: **Amazon**, next to Checking and Card.
- Options: **Whose account** (household member, required; "+ Add person" inline using existing household members), **file** (ZIP or CSV), **date range** ("everything" or "only orders after the last import for this person", default the latter).
- Upload → server parses → **preview**: count of orders/items, date range, total, how many are new vs already imported, how many matched to card charges. Confirm → import. No category assignment step (item types are automatic, editable later).

### Parsing

- Retail order history CSV (`Retail.OrderHistory.*`) columns used: Order ID, Order Date, Ship Date, Product Name, ASIN, Quantity, Unit Price, Total Owed (shipment item total incl. tax), Order Status / Shipment Status, Payment Instrument Type (last 4 digits if present). Returns file (`Retail.OrdersReturned*` / customer returns), if present: Order ID, ASIN, refund amount, date.
- Header-driven (by column name, tolerant of column order and extra columns); a missing required column is a clear error. Money parsed with Decimal.
- Cancelled items skipped. Addresses, gift fields, tracking numbers not read.

### Storage (new tables)

- `amazon_imports`: id, user_id, member_id, imported_at, file kind, rows read/added/skipped.
- `amazon_order_items`: id, user_id, member_id, order_id, order_date, ship_date, asin, product_name, quantity, item_total (Decimal), payment_last4, item_type (category id or short label), matched_card_txn_id (nullable), import_id. Unique on (user_id, member_id, order_id, asin, ship_date) for dedupe.
- `amazon_refunds`: order_id, asin, amount, date, member_id, user_id (if the returns file is present).
- Delete-by-person/import option in Settings (privacy).

### Matching to card charges (coverage only)

- Group items into shipments by (member, order_id, ship_date); shipment total = sum of item totals.
- Match a shipment to one Amazon-looking card transaction (any card or checking) with amount equal within $0.01 and date within ship_date −1…+3 days; prefer payment last4 = card last4 when present. Each card transaction matched at most once. Unmatched both ways are shown, not forced.
- Matching runs at import and can be re-run (new card transactions arrive later).

### Item types

- Each item gets an item type from the app's existing categories: rules first (product-name keyword rules, editable), then remembered per ASIN when the user changes one. Default "Uncategorized". This only labels Amazon items; it never touches card transactions.

### Spending → Amazon tab

- Month range picker shared with the other Spending tabs.
- Stacked monthly bars by **person** (toggle to stack by **item type**).
- Per-person totals with average per month.
- Top items / item types table for the selected month; click an item type to see its items.
- Coverage line: "Imported orders explain $X of $Y Amazon card charges this period (Z%)", with the unmatched charges listed, so the user knows when a re-import is due ("last import: Dan, Dec 29").
- Hidden-balance mask respected the same way the rest of Spending handles amounts.

## Decided with the user

- Separate Amazon accounts → each import is tagged to one household member; "by whom" is exact.
- Context only (approach 1): no effect on budget or forecast numbers.
- **Scope of "Amazon" = online store orders only.** Card/checking charges count as Amazon when the description matches Amazon retail patterns (e.g. `AMAZON`, `AMZN Mktp`, `Amazon.com`). Whole Foods, Prime membership, Kindle, Audible and Prime Video charges are excluded from the coverage denominator and the unmatched list. Patterns live in one place so they can be adjusted.
- Instructions in-app, a new Import item with options, and an Amazon-only spending breakdown.

## Calls made after the builder check (Iris's calls, user can override)

- **Month = charge date.** Monthly spend uses the shipment's matched card-charge date, falling back to ship date, then order date, so the Amazon tab agrees with card statements. "After last import" cutoff uses order date minus 30 days, relying on dedupe, so late-shipping orders aren't missed.
- **Dedupe key:** (user, member, order_id, asin, ship_date or "unshipped", line index within the order). Unshipped/blank ship-date items are imported and re-matched on a later import once shipped (an import updates an existing unshipped row instead of duplicating).
- **Matching:** one-to-one first (amount within $0.01, charge date ship_date −1…+3 days, prefer last4). Then a bounded fallback: one charge vs. the sum of 2–4 same-order or same-day shipments for that member. Gift-card / promo-paid shipments simply stay unmatched. Success target: ≥ 80% of Amazon card dollars explained after both people import; the coverage line shows the real figure.
- **Refunds:** netted in the refund's month as negative amounts on the item they belong to (shown as a "Refunds" line under the month, not separate bars). Refund credits on the card are matched for coverage the same way as charges.
- **Item types** reference the existing `categories` table (`item_category_id`). New tables `amazon_type_rules` (keyword → category) and `amazon_asin_types` (ASIN → category, written when the user changes an item's type). Editing is inline on the Amazon tab's item list; keyword rules are listed/edited in a small panel on the same tab.
- **Household members:** reuse `household_members`. Deleting a member with Amazon data is refused unless the user first deletes that member's Amazon imports; renames just flow through. An import can be reassigned to another member from the import history list (Settings → Amazon data), alongside delete.
- **Preview/confirm:** copy the existing Checking/Card import pattern for preview vs. commit (the builder checks how `Import.tsx` / its router hold the parsed rows and mirrors it; no extracted files on disk).
- **Spending month range:** reuse whatever the existing tabs use.

## Left to the builder

- Exact column-name variants seen in real exports (verify against a real file the user provides; tests use invented rows).
- Keyword rule seed list for item types.
- Exact chart component reuse from the existing Spending tab.
