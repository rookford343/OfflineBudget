# Itemized lowest points — design

Date: 2027-01-01 · Status: draft for Dan's approval

## Intent
The email's "What changed" receipts (spec 2027-01-01-email-what-changed-receipts) can only be as detailed as the stored explanation. Today Safety Margin, Lowest next month and the 3-month low each store their low point as ONE row ("Lowest projected checking balance $X"), so a receipt just restates the change. Dan: "Do both" — fold matching figures now, and dig deeper so the low point itself explains why it moved.

## Worked example that drives this (Dan, 2027-01-01)
The email showed all three lows "+$1,915.72" with an activity list that didn't add up. The real trace, read off the forecast walk before vs after: Dec 31 "Danny's Paycheck 2" estimate +$6,600.00 (SS-boosted) was replaced by the actual payroll +$6,515.72, and the real savings transfer +$2,000.00 posted (pending credits aren't counted until posted). 6,515.72 + 2,000 − 6,600 = +1,915.72. Dan: "The what changed should follow you through this logic every time. I should not have to guess." So the ladder's children must be the individual walk entries (name, date, estimate vs actual), so the before/after diff names exactly these three items.

## Decision
Build each low point's explanation as a ladder read off the SAME forecast walk that found it (no extra `build_forecast` call, no number changes):

- `Checking today` (start) — the balance the walk starts from
- `+ Money in before <low date>` — children: each income/transfer-in entry, grouped by name
- `− Bills before <low date>` — children: recurring bills from checking
- `− Card payments before <low date>` — children: per card (statement payoffs and estimates)
- `− Planned one-offs / savings / other` — only rows that are non-zero; children per item
- result = the low point, exactly (validated with `explain.replay`; if the ladder doesn't replay to the reported low, fall back to today's single row so nothing wrong is ever shown)

Applies to `lookahead_minimum`, `next_month_minimum`, and Safety Margin's "Lowest point through <date>" start row (its add-backs and card-bill rows stay as they are, below the ladder).

Children are keyed by entry name + date + estimate/actual, so a projected item replaced by its actual shows as two parts (estimate removed −X, actual +Y). The start row is the walk's own anchor balance (including any actuals on its first days), so nothing falls into an unexplained gap.

Because the rows carry over between snapshots, the email receipt then reads like "Money in before Feb 25 +$6,515.72 · Payroll" and the bridge bars get real steps. The app's "How it's calculated" popups show the same ladder.

## Approaches considered
- Ladder grouped by kind (chosen): short receipt, detail in children.
- One row per forecast entry: exact but long (dozens of rows over 3 months).
- Keep single row, explain only in email from the walk diff: duplicates logic outside the explanation system.

## Constraints
- Display only: every displayed number stays byte-identical (calc_guard; docs/architecture.md rules). Add a calculation-changelog note that the explanation shape changed, not the value.
- First email after deploy compares an old single-row snapshot to a new ladder: the receipt shows "Lowest projected checking balance removed" plus the new rows; still sums exactly. One-time.
- Locked statement-payoff dips keep their current labelling.
