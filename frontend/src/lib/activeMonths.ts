// Seasonal recurring bills: RecurringItem.active_months is a list of month
// numbers 1-12 (null/empty = every month). Presentation helpers only; the
// backend decides when a bill actually fires.

const SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** Is the item active in calendar month `month` (1-12)? */
export function isActiveInMonth(months: number[] | null | undefined, month: number): boolean {
  return !months || months.length === 0 || months.includes(month);
}

/** Badge text: "" for a year-round item, "Apr–Nov" for a contiguous run
 *  (wrapping the year end is contiguous: "Nov–Mar"), else "6 months". */
export function activeMonthsLabel(months: number[] | null | undefined): string {
  if (!months || months.length === 0 || months.length >= 12) return "";
  const set = new Set(months);
  // A run's first month is one whose predecessor (wrapping) is not active.
  const starts = months.filter((m) => !set.has(m === 1 ? 12 : m - 1));
  if (starts.length !== 1) return `${set.size} months`;
  const first = starts[0];
  const last = ((first - 1 + set.size - 1) % 12) + 1;
  return first === last ? SHORT[first - 1] : `${SHORT[first - 1]}–${SHORT[last - 1]}`;
}

/** Form state (set of selected months) -> API value: all twelve means "every
 *  month", sent as null. An empty selection is NOT "every month" -- the form
 *  must block it (see hasNoMonthsSelected); null is returned only so a caller
 *  that skipped the check can't send an empty list the API rejects. */
export function activeMonthsPayload(selected: number[]): number[] | null {
  const unique = [...new Set(selected)].sort((a, b) => a - b);
  return unique.length === 12 || unique.length === 0 ? null : unique;
}

/** True when the form has deselected every month: nothing to save. */
export function hasNoMonthsSelected(selected: number[]): boolean {
  return selected.length === 0;
}

export const ALL_MONTHS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];
export const MONTH_SHORT = SHORT;
