/** Shapes of GET /amazon/summary and the chart-row builder for the Spending → Amazon tab. */

export interface AmazonSummary {
  months: {
    month: string;
    total: string;
    refunds: string;
    by_member: { member_id: number; name: string; total: string }[];
    by_type: { category_id: number | null; name: string; color: string | null; total: string }[];
    wants_total: string;
  }[];
  members: {
    member_id: number;
    name: string;
    total: string;
    monthly_average: string | null;
    last_import_date: string | null;
  }[];
  coverage: {
    amazon_charges_total: string;
    explained_total: string;
    percent: string;
    unmatched: { kind: "card" | "checking"; id: number; date: string; amount: string; description: string }[];
  };
  /** null when the user has no "Wants" category. */
  wants_total: string | null;
  wants_monthly_average: string | null;
}

export interface StackKey { key: string; label: string; color: string }
export type StackRow = { month: string } & Record<string, number | string>;

/** Fixed palette; member colors follow member order. */
export const AMAZON_PALETTE = ["#6366f1", "#f59e0b", "#10b981", "#ef4444", "#06b6d4", "#a855f7", "#84cc16", "#ec4899"];

/**
 * Recharts rows `{month, [key]: number}` plus the stack keys. Every row carries every key
 * (0 when absent), so keys stay stable across months. Numbers only feed bar heights.
 */
export function stackRows(summary: AmazonSummary, mode: "member" | "type"): { rows: StackRow[]; keys: StackKey[] } {
  const keys: StackKey[] = [];
  const seen = new Set<string>();
  const add = (key: string, label: string, color: string | null) => {
    if (seen.has(key)) return;
    seen.add(key);
    keys.push({ key, label, color: color ?? AMAZON_PALETTE[keys.length % AMAZON_PALETTE.length] });
  };

  if (mode === "member") {
    for (const m of summary.members) add(`m${m.member_id}`, m.name, null);
    for (const mo of summary.months) for (const m of mo.by_member) add(`m${m.member_id}`, m.name, null);
  } else {
    for (const mo of summary.months) for (const t of mo.by_type) add(`t${t.category_id ?? "none"}`, t.name, t.color);
  }

  const rows = summary.months.map((mo) => {
    const row: StackRow = { month: mo.month };
    for (const k of keys) row[k.key] = 0;
    if (mode === "member") for (const m of mo.by_member) row[`m${m.member_id}`] = Number(m.total);
    else for (const t of mo.by_type) row[`t${t.category_id ?? "none"}`] = Number(t.total);
    return row;
  });
  return { rows, keys };
}

/** The month picked on the chart, if it was picked for the range now shown and is still charted. */
export function selectedMonth(
  picked: { month: string; range: string } | null,
  range: string,
  rows: { month: string }[],
): string | null {
  if (!picked || picked.range !== range) return null;
  return rows.some((r) => r.month === picked.month) ? picked.month : null;
}

export interface TooltipEntry { name: string; value: number; color: string }

/** Tooltip rows: zero entries dropped, largest first. (The month total comes from the backend, not a sum here.) */
export function tooltipEntries(
  payload: { name?: unknown; value?: unknown; color?: unknown }[] | undefined,
): TooltipEntry[] {
  return (payload ?? [])
    .map((p) => ({ name: String(p.name ?? ""), value: Number(p.value) || 0, color: String(p.color ?? "") }))
    .filter((e) => e.value !== 0)
    .sort((a, b) => b.value - a.value);
}

/** A month's backend-computed figures (total net of refunds, Wants), for the tooltip and item panel. */
export function monthFigures(summary: AmazonSummary, month: string | null | undefined): { total: string; wants: string } | null {
  const m = summary.months.find((x) => x.month === month);
  return m ? { total: m.total, wants: m.wants_total } : null;
}

/** "Parent › Child" for a category in a flattened list (see flattenCategories); "#id" if unknown. */
export function categoryLabel(flat: { id: number; name: string; parentName?: string | null }[], id: number): string {
  const c = flat.find((x) => x.id === id);
  if (!c) return `#${id}`;
  return c.parentName ? `${c.parentName} › ${c.name}` : c.name;
}

/** The untyped item to show next: the first in the queue that wasn't skipped. */
export function currentReviewItem<T extends { id: number }>(items: T[], skipped: Set<number>): T | null {
  return items.find((i) => !skipped.has(i.id)) ?? null;
}

/**
 * 1-based position of the current card. `total` is the queue size when the review opened;
 * items saved (or typed by ASIN propagation) have left `itemsLeft`, skipped ones stay but count as handled.
 */
export function reviewPosition(total: number, itemsLeft: number, skippedCount: number): number {
  return Math.max(1, Math.min(total, total - itemsLeft + skippedCount + 1));
}

/** What a key press means inside the untyped review card (the card scopes the listener; this scopes the field). */
export function reviewKeyAction(e: { key: string; tag: string; editable: boolean }): "save" | "skip" | null {
  if (e.editable || e.tag === "INPUT" || e.tag === "TEXTAREA") return null;
  if (e.key === "Enter") return e.tag === "BUTTON" ? null : "save";
  if (e.key === "ArrowRight") return e.tag === "SELECT" ? null : "skip";
  return null;
}
