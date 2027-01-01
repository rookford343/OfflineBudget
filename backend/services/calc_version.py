"""Version of the money-calculation rules.

Hand-bumped integer. Bump it in any commit that changes what a calculation
means (not refactors that keep every figure identical), and add a matching
`- vN:` line to the "Calculation changelog" in docs/architecture.md.
"""

CALC_VERSION: int = 30

# Copied from the "Calculation changelog" in docs/architecture.md (a test keeps
# them equal); change history quotes it when a figure moved because the rules did.
CALC_CHANGELOG: dict[int, str] = {
    1: "baseline after 2026-11-06 fixes.",
    2: "one real-spending rule; refunds net everywhere; savings budget lines show money moved to savings",
    3: "one pending freshness rule",
    4: "one walk policy; weekend overrides",
    5: "card-payment model shared by forecast and snapshot; scenario card bills in Safety Margin",
    6: "one cushion for safety, risk and wish list",
    7: "budget export reads the Budget page's actuals",
    8: "subscription-fallback cards no longer double-count in Safety Margin; refunds match by lookback, not query window",
    9: "risk banner skips locked statement-payment dips, like the 3-month low",
    10: "net worth has one recipe; assets include account balances",
    11: "Available to Spend rebuilt before budgets on the shared layer",
    12: "Available to Spend counts balance-only cards like Left to Spend",
    13: "a card payment credited but not yet in checking stays in the forecast until the debit lands",
    14: "a monthly bill already paid earlier this month is no longer projected again later in the month; a weekend-1st bill shifted into the prior month still projects, or paid up to 3 days early",
    15: "the Dashboard's lowest points now include a statement payment that is already locked in, matching the Forecast tab; Safety Margin still leaves it out",
    16: "a one-off charged to a card no longer lowers the savings forecast; card bills are paid from checking only",
    17: "Safety Margin now looks through the payment date of the card statement you are spending into, not just the end of next month, and its per-day figure spreads over the days until that statement closes",
    18: "a card bill whose real charge already showed up on its card (pending or posted, up to 7 days early) counts as charged now: Safety Margin, Left to Spend and the Forecast tab's card estimate no longer count it a second time until its date, and an unlinked charge settles a bill by name only on a word that is not a billing platform (an Apple or Amazon charge no longer settles an unrelated Apple or Amazon bill), with the bill's entered statement amount used for the amount match",
    19: "a card bill whose real charge posted to its card up to 7 days early now nets out of the weekly Spendable pacer's card spend at the charge's date instead of counting as discretionary until the bill's date; the subscription fallback and the next cycle's subscription projection no longer add a bill already pending or posted on its card, including one dated after the statement close; a card with no cycle estimate keeps an early-charged bill in its payoff (nothing else holds the charge), on the Safety Margin walk too",
    20: "Safety Margin adds an early-charged card bill (its real charge already on its card, its own date still ahead) back as charged only once the lowest point falls on or after the card payment that holds that charge; a low before that payment keeps the bill subtracted, so the margin no longer reads high by the bill until its date (Left to Spend is unchanged)",
    21: "Safety Margin finds the card payment that holds an early-charged card bill by the card (not its name) and by the charge's own statement, so a charge made before a statement closed is held by that statement's locked payoff and no longer reads the margin low by the bill; a posted early charge dated after the card's last balance refresh is not added back, since the card's balance does not hold it yet, unless it was entered by hand (that raises the balance directly); a pending early charge is never held by a closed statement's locked payoff, only by the next cycle estimate (Left to Spend is unchanged)",
    22: "Safety Margin's floor now hides only a locked card payment, not the whole day: from a locked payoff through to the next income day each day counts as its balance with the locked payoff amounts added back, so a second card's estimate due the same day, and ordinary bills in that stretch, count again (a card already locked no longer hides another card's payment on its due date until that statement closes); the risk banner and weekly digest read the same floor, and the displayed lows are unchanged",
    23: "Checking-level rule top-ups and sweeps are suggestions only; no number counts them until accepted as a planned transfer.",
    24: "a pending card-payment debit that pays the previous statement (the card shows a matching payment credit, with no posted debit of its own, dated on or before the close of the statement `balance_due` holds) no longer reduces that statement's locked payment or the next estimate; it still comes off checking today.",
    25: "a statement entered by hand after its close is no longer erased by a sync that still reports the previous statement: balance_due, its entry time and the due date stay until the provider reports the newer statement.",
    26: "an entered statement amount on a card-paid bill now counts in that card's cycle estimate and subscription fallback (it already counted in Leftover and the card add-back), so the card payment moves by exactly the difference from the modelled amount.",
    27: "a bonus allocation \"keep\" step holds back part of a landed bonus in checking: enough to cover the forecast's low from the payout until the next bonus into that account, plus the cushion, rounded up; the steps after it get what is left, and are cut further when needed so the money staying in checking rises by at least that need (or as close as the bonus allows).",
    28: "a recurring bill can be seasonal (`active_months`, e.g. lawn care April to November): it never fires on a date outside its months, in the forecast, Left to Spend, card estimates, email, matchers and prompts alike. Per-month figures (the Recurring breakdown, the scenario strip) show an off month as 0, not a yearly average, and the contingency floor adds up the next three real months. Items without a season are unchanged.",
    29: "planned transfers are now verified after every bank sync (the Plaid-only and manual syncs too, not only the 7am full sync), so a real transfer no longer double-counts with its plan until the next morning.",
    30: "the three lowest-point explanations (Safety Margin's starting low, the 3-month low, the next-month low) are now a ladder of the forecast-walk entries behind the low (Money in, Bills, Card payments, Other planned, each item with its date, marked estimate until it posts) instead of one row, so the email's What changed names the exact items that moved a low. Explanation shape only; every value is unchanged.",
}
