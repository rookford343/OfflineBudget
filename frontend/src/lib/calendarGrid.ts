/**
 * Month grid for the Daily tab. `month` is 1-12. Sunday-first: leading nulls
 * for the weekday offset, then 1..daysInMonth, padded with nulls to a full week.
 */
export function calendarGrid(year: number, month: number): (number | null)[] {
  const offset = new Date(year, month - 1, 1).getDay();
  const days = new Date(year, month, 0).getDate();
  const cells: (number | null)[] = [];
  for (let i = 0; i < offset; i++) cells.push(null);
  for (let d = 1; d <= days; d++) cells.push(d);
  while (cells.length % 7 !== 0) cells.push(null);
  return cells;
}

/** Shading intensity 0..1 for a day's total against the month's busiest day. */
export function shade(total: number, max: number): number {
  if (!(max > 0)) return 0;
  return Math.min(1, Math.max(0, total / max));
}
