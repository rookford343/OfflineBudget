import { fmt } from "./utils";

export interface DailyRow {
  date: string;
  total: number;
}

export interface PacePoint {
  day: number;
  current?: number;
  previous?: number;
}

/** Running sum per day index. */
export function cumulative(days: DailyRow[]): number[] {
  let sum = 0;
  return days.map((d) => (sum += d.total));
}

/**
 * One point per day number 1..max(month lengths). The current line stops at
 * `todayDay`; the previous line stops at the previous month's last day.
 */
export function pacePoints(cur: DailyRow[], prev: DailyRow[], todayDay: number): PacePoint[] {
  const c = cumulative(cur);
  const p = cumulative(prev);
  const n = Math.max(cur.length, prev.length);
  const out: PacePoint[] = [];
  for (let day = 1; day <= n; day++) {
    const pt: PacePoint = { day };
    if (day <= todayDay && day <= c.length) pt.current = c[day - 1];
    if (day <= p.length) pt.previous = p[day - 1];
    out.push(pt);
  }
  return out;
}

/**
 * Straight-line month-end projection vs the previous month's total. The
 * label carries the amount unmasked; the caller masks it when balances are hidden.
 */
export function projection(
  spentSoFar: number,
  todayDay: number,
  daysInMonth: number,
  prevTotal: number,
  prevMonthLabel = "last month",
): { projected: number; diff: number; label: string } | null {
  if (spentSoFar === 0 || todayDay <= 0) return null;
  const projected = (spentSoFar / todayDay) * daysInMonth;
  const diff = projected - prevTotal;
  const dir = diff < 0 ? "less" : "more";
  return { projected, diff, label: `On pace for ${fmt(Math.abs(diff))} ${dir} than ${prevMonthLabel}` };
}

/** The pill under the pace header: projection copy, "No spending yet" at zero, else nothing. */
export function paceLabel(
  spentSoFar: number,
  proj: { diff: number; label: string } | null,
): { text: string; tone: "less" | "more" | "neutral" } | null {
  if (proj) return { text: proj.label, tone: proj.diff < 0 ? "less" : "more" };
  if (spentSoFar === 0) return { text: "No spending yet", tone: "neutral" };
  return null;
}

/** Whole-percent difference of `current` from `average`; null when there is no usable average. */
export function vsAveragePct(current: number, average: number | null): number | null {
  if (average === null || average === 0) return null;
  return Math.round(((current - average) / average) * 100);
}

const pad2 = (n: number) => String(n).padStart(2, "0");

/** Days elapsed in a month (`month` 1-12): today's day-of-month for the current month, else the month's length. */
export function daysElapsedInMonth(year: number, month: number, today: Date): number {
  const len = new Date(year, month, 0).getDate();
  const isCurrent = today.getFullYear() === year && today.getMonth() + 1 === month;
  return isCurrent ? Math.min(today.getDate(), len) : len;
}

/** ISO end date for a month's total query: min(today, last day of the month). */
export function monthEndForQuery(year: number, month: number, today: Date): string {
  return `${year}-${pad2(month)}-${pad2(daysElapsedInMonth(year, month, today))}`;
}

/** Average per elapsed day; never divides by less than one day. */
export function dailyAverage(total: number, elapsedDays: number): number {
  return total / Math.max(1, elapsedDays);
}

/** The backend's total for `ym` ("YYYY-MM") from a /spending/monthly response; 0 when the month has no spending. */
export function monthTotalFor(rows: { month: string; total: string | number }[] | undefined, ym: string): number {
  const row = rows?.find((r) => r.month === ym);
  return row ? Number(row.total) : 0;
}

/** True only while a query is actually fetching new data behind placeholder (kept previous) data; a disabled query holding placeholder data never fetches, so it must not show "Updating…". */
export function isRefreshing(q: { isFetching: boolean; isPlaceholderData: boolean }): boolean {
  return q.isFetching && q.isPlaceholderData;
}
