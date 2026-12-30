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

const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

/** The 12 months of a year with their lengths (leap years handled by Date). */
export function yearMonths(year: number): { month: number; name: string; days: number }[] {
  return MONTH_NAMES.map((name, i) => ({ month: i + 1, name, days: new Date(year, i + 1, 0).getDate() }));
}

/**
 * "Saturdays are your biggest days — 31% of big-spend days" from the backend's
 * weekday stats (share is a 0..1 backend figure). Null when no weekday has a
 * big-spend day. Ties go to the earliest weekday.
 */
export function patternHeadline(weekdays: { name: string; big_days: number; share: number }[]): string | null {
  let best: { name: string; big_days: number; share: number } | null = null;
  for (const w of weekdays) if (w.big_days > 0 && (!best || w.big_days > best.big_days)) best = w;
  return best ? `${best.name}s are your biggest days — ${Math.round(best.share * 100)}% of big-spend days` : null;
}

/**
 * "Thursdays are your lightest days — about $X on an average Thursday" from the
 * backend's lightest weekday (first of `quiet`) and its backend avg_spend. The
 * caller supplies the (maskable) money formatter; no figure is computed here.
 */
export function quietHeadline(
  weekdays: { weekday: number; name: string; avg_spend: string | number }[],
  quiet: number[],
  money: (v: number) => string,
): string | null {
  const w = weekdays.find((x) => x.weekday === quiet[0]);
  if (!w) return null;
  return `${w.name}s are your lightest days — about ${money(parseFloat(String(w.avg_spend)))} on an average ${w.name}`;
}

/** The part of the month with the lowest backend avg_spend (earliest on ties). */
export function lightestPart(
  parts: { label: string; avg_spend: string | number }[],
): { label: string; avg: number } | null {
  let best: { label: string; avg: number } | null = null;
  for (const p of parts) {
    const avg = parseFloat(String(p.avg_spend));
    if (!best || avg < best.avg) best = { label: p.label, avg };
  }
  return best;
}

export function noSpendLine(n: number): string {
  return `${n} no-spend ${n === 1 ? "day" : "days"} in the last 12 months`;
}
