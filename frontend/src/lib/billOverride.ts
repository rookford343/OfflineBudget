/** Inline actual-amount entry for a recurring bill: who gets it, and which
 *  due date it is keyed to. The backend (month_base, card_payment_model) reads
 *  the same (item, due date) key, so both must agree on the date. */

/** Only monthly expenses get inline actual entry: yearly and quarterly bills
 *  need a month as well as a day, and monthly utilities are the case that
 *  actually restates every cycle. Card-paid bills count (a utility on autopay
 *  to a card is restated like any other); the card's cycle estimate honours
 *  the entered amount. */
export function canOverrideBill(item: { type: string; frequency: string; card_id?: number | null }): boolean {
  return item.type === "expense" && item.frequency === "monthly";
}

/** Next occurrence of a monthly item's due day, on or after `now`. Matches the
 *  backend's rule: day_of_month 0 is the last day of the month, and a day past
 *  the end of a short month clamps to its last day. */
export function nextMonthlyDue(dayOfMonth: number, now: Date = new Date()): string {
  const daysIn = (y: number, m: number) => new Date(y, m + 1, 0).getDate();
  const dayFor = (y: number, m: number) => (dayOfMonth === 0 ? daysIn(y, m) : Math.min(dayOfMonth, daysIn(y, m)));
  let y = now.getFullYear(), m = now.getMonth();
  if (dayFor(y, m) < now.getDate()) { m += 1; if (m > 11) { m = 0; y += 1; } }
  const d = dayFor(y, m);
  return `${y}-${String(m + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
}
