# User guide

## Using OfflineBudget on your phone

Open the app's address on your phone while on the home Wi-Fi (`https://df-macbookpro16.local`), then use Safari's Share menu and choose **Add to Home Screen**. The app opens full screen like any other app.

Below 1024px wide the Dashboard switches to a phone layout: the Safety Margin for this week on top, Spendable this week beneath it, then upcoming one-offs and anything that needs your attention. A banner appears when the Mac can't be reached; nothing is cached on the phone except the app shell and your sign-in.

## Plan a one-off

Use this before a purchase to see what it does to your Safety Margin, then keep it in the plan.

1. On the Dashboard, tap **+ Plan a one-off** (on a computer it sits in the Household Snapshot header).
2. Fill in **What**, **Amount** and **When**. **Pay with** starts on your first card; switch it to a checking account if that is how you will pay (the preview then uses that account's Safety Margin; for a card it uses your primary checking).
3. Once an amount and a date are in, the sheet shows the effect a moment after you stop typing:
   - **Safety Margin (this week)**, before and after. It turns red if the result is below zero.
   - **This month**, before and after.
   - For a card, how much it adds to the card payment, and the date that payment is due.
4. Tap **Add to plan** to keep it (the Dashboard, Forecast and planned one-offs update), or **Cancel** to leave without saving anything. Previewing never saves anything.

Notes:

- The preview uses the same calculation as the Dashboard, so after you add the one-off the Dashboard shows the "after" figure.
- Spendable this week isn't previewed; it updates after you add the one-off.
- A card purchase does not touch checking until the card's statement is paid, so the Safety Margin may not move at all even though the card line shows the extra amount.
- With balances hidden, every figure in the sheet is hidden too.
- To remove a one-off later, delete it from the planned one-offs list.

## Spending insights

The Spending page is for seeing where money goes. It is context only: nothing here changes Safety Margin, Left to Spend, the forecast, budgets, digests or emails.

**Hide constant expenses.** A switch next to the source picker, on by default and remembered in your browser. A charge counts as constant when it is a fixed bill, such as the mortgage or a subscription. That means it sits in a fixed (non-discretionary) category, or it is linked to a Recurring item. The exception is any Recurring item marked "amount varies" (electric, water, gas). Those always stay visible, because they change month to month and are worth watching. Charges with no category and no Recurring link count as variable, so a subscription that is neither in a fixed category nor linked to a Recurring item will still show. To hide it, link it to its Recurring item. Turn the switch off to see everything.

**Pace line.** Cumulative spending this month against last month, lined up by day number, with a rough projection for the month's end. The "spent so far" figure matches this month's bar in the Monthly chart.

**What changed.** Cards that call out categories running hotter or cooling off compared with their recent monthly average, and merchants you have not paid in the past year.

**Detail panels.** Click a category or merchant to open a 12-month history with the average and its top merchants.

**Daily tab.** A month calendar where darker days mean more spending. Use the arrows to move between months (you cannot go past the current one). The header shows the month total (the same figure as the Monthly chart and the pace line) and the daily average, which divides by the days so far this month or by the full length of a past month. Click a day to list its charges under the calendar, headed by that day's date, total and charge count, and click it again to close the list. On a phone the calendar shows only the day numbers; touch a day for its amount. The tab follows the source picker and the constant-expense switch. With balances hidden, every amount is hidden too.

**Purchase date vs posting date.** The calendar, the day list and the patterns count a charge on the day you made the purchase, not the day the bank posted it, so a Saturday purchase that posts Monday shows on Saturday (and one made on the 31st that posts on the 2nd stays on the 31st). Bank-synced charges carry the purchase date when the bank provides it; charges without one use the posting date. Older CSV rows already use the statement's transaction date. The month total above the calendar, the Monthly chart, budgets and the forecast still use posting dates, so the calendar's days can differ slightly from them near a month's edge.

The **Month | Year** switch above the calendar flips to a whole-year view: twelve small month grids on one shared shade scale (the year's busiest day is darkest), with arrows to move between years (not past the current one). The small days show only numbers; hover or touch one for its amount, or click it to jump to that month with the day's charges open. Under the calendar, in both views, **When you spend big** looks at the last 12 months and calls your top 10% of spending days "big-spend days". It shows a headline (for example, which weekday has the most), bars by weekday with the average day and by time of month (1-7, 8-14, 15-21, 22-end), your most common dates, and your five biggest days; click one to jump to it. Below it, **When you spend less** names your lightest weekday with its average day, the lightest stretch of the month, and how many no-spend days you had in the last 12 months. With fewer than 20 days of spending in that window it says "Not enough history yet". This is context only and never changes your forecast or budgets.

## Import your Amazon orders

The Amazon tab under Spending shows what you bought behind each Amazon card charge. It is context only; it never changes Safety Margin, Left to Spend or any other figure.

1. Sign in to **your own** Amazon account and open Account & Lists, then **Request Your Data**.
2. Choose **Your Orders**, submit, and confirm the email Amazon sends.
3. When Amazon emails that your data is ready (a few hours to a few days), download the ZIP (`Your Orders.zip`, up to 50 MB).
4. Come back to Import → Amazon, pick whose account it is, and upload the ZIP. The app reads only `Order History.csv` and `Refund Details.csv`; photos and other files in the ZIP are ignored. Review the preview, then confirm.
5. Repeat for each person. Re-import every month or two; orders already imported are skipped, and an item that hadn't shipped yet is updated (or removed, if Amazon's newer file no longer lists it because it was cancelled).

Only the last 3 years of Amazon data are kept: older orders and refunds are skipped on import (the preview says how many) and any already stored are deleted automatically each day. Your item-type rules and remembered types are not affected.

Items shipped to an address other than your usual one are typed **Gifts** (if you have that category) and show a "gift?" badge; the address itself is never stored, only that yes/no. Amazon's data ZIP also carries `Return Requests.csv`, which the app uses to fill in which product a refund was for. Items imported before gift detection existed pick it up when you re-import the same ZIP (already-imported rows are not duplicated). Default typing rules (toys, jewelry, storage and similar) are added automatically at startup and only ever fill in untyped items.

On the Amazon tab you can filter by month, person and item type, and change an item's type. A change is always remembered for that product (its ASIN): its other purchases, and future imports of it, get the same type. Each Amazon charge on your card is matched to the shipment that explains it; unmatched shipments are shown as such.

To change which person an import belongs to, re-run the matching, or delete an import, go to Settings → Household → **Amazon data**. Deleting asks for an inline confirmation and removes that import's items.

## Recurring category groups

On the Recurring tab, **Choose groups** lists your expense categories, with subcategories under their parent's name. Check the lowest-level category you want, for example Subscriptions, and the items filed directly on it fold into a single header at the top of Checking Expenses and Credit Card Charges, showing the category name, item count and monthly total. Click the header to expand it and edit the items inside. Checking a parent does not pull in its subcategories' items; check each one you want. A category used on both checking and card items gets a header in each list, each with its own total.

Everything not in a group stays below an "Everything else" divider in due-day order. Uncheck a category to put its items back. This only changes how the lists look; no forecast, budget or email numbers change.
