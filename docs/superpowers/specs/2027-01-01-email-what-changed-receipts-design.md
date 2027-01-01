# Email "What changed": receipts, then bridge bars — design

Date: 2027-01-01 · Status: approved by Dan ("Yes")

## Intent
Dan finds the daily email's "What changed since last email" section hard to read. He wants to see **why each number changed, with the math**. From a mockup gallery he picked A (a receipt per number) and B (bridge bars), shown one after the other, not combined: "I would just like to see A but then after it show B."

## Decisions
- **Section A — receipts.** One receipt per figure that moved (all of `SINCE_KEYS`: Spendable this week, Safety Margin, Lowest next month, 3-month low, Checking), in today's order. Header: label, old → new, signed change. Rows: one per receipt math line (`HistoryMathLine`) with its signed change; under it a muted detail line with its old → new and its `parts` (e.g. each bill or card). A bold "Change" row that equals the header's change exactly. Below the receipt, a muted "Activity behind this" list of that figure's causes (store-level items), capped like today.
- **Section B — bridge bars**, after all of A, same figures and order: "Last email" bar → one bar per receipt row (red = pulled down, green = pushed up, zero-width marker for $0) → "Now" bar. Bars built with email-safe tables (no positioning, no CSS that Gmail strips). One scale per figure.
- **Math must add up.** Lines come from the stored explanation math (only that reconciles). A derived figure (e.g. Spendable this week from left_to_spend) uses its parent's lines plus one final adjustment row (e.g. "This week's share") so rows sum to the figure's own change. If a figure has no usable math, its receipt shows the header and activity only, and B skips it.
- **Paid bills keep both lines** (Checking −X, Bills before payday +X): honest math. My call.
- **Replaced:** today's shared top-line + reasons list and the single Safety Margin receipt.
- **Plain-text email:** A only (receipts as indented text), no B.
- Display only: no calculation, snapshot, or number changes.

## Approaches considered
- A then B, separate (chosen by Dan).
- Combined receipt with a bar per line (mocked as "Option 1") — Dan preferred separate.
- Reason-based rows (the original A mock) — rejected: causes aren't attributed per figure, so rows wouldn't reliably add up.

## Constraints
Inline-styled HTML email; readable on a phone width; no real amounts in commit messages; tests never touch data/budget.db.
