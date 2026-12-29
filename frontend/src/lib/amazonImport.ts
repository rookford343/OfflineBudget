import type { QueryClient } from "@tanstack/react-query";
import { fmt } from "./utils";
import { maskMoneyText } from "./maskMoney";

export interface AmazonPreviewStats {
  orders: number;
  items: number;
  refunds: number;
  new_items: number;
  existing_items: number;
  first_date: string | null;
  last_date: string | null;
  total: string;
  /** Rows dropped as unreadable or from Whole Foods; shown when non-zero. */
  skipped?: number;
  /** Items and refunds older than 3 years, dropped by the server. */
  too_old?: number;
}

/** The server applies the 30-day overlap, so the last order date goes up as-is. */
export function defaultSince(lastOrderDate: string | null): string | null {
  return lastOrderDate;
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

export function previewSentence(stats: AmazonPreviewStats, hidden = false): string {
  const tooOld = stats.too_old ? ` ${stats.too_old} older than 3 years skipped.` : "";
  if (stats.items === 0) {
    const none = stats.refunds > 0 ? `No orders in this file, ${plural(stats.refunds, "refund", "refunds")}.` : "No orders found in this file.";
    return none + tooOld;
  }
  const base =
    `${plural(stats.orders, "order", "orders")}, ${plural(stats.items, "item", "items")}, ` +
    `${fmt(stats.total)} from ${stats.first_date} to ${stats.last_date} — ` +
    `${stats.new_items} new, ${stats.existing_items} already imported.`;
  const skipped = stats.skipped ? ` ${stats.skipped} skipped (Whole Foods or unreadable rows).` : "";
  return maskMoneyText(hidden, base + skipped + tooOld);
}

/** Clear message for upload failures: 413 too large, 422 carries a safe `detail`. */
export function uploadErrorMessage(e: any, fallback: string): string {
  const status = e?.response?.status;
  if (status === 413) return "That file is too large. Upload the ZIP Amazon sent, or just the Retail.OrderHistory CSV from inside it.";
  if (status === 422 && typeof e?.response?.data?.detail === "string") return e.response.data.detail;
  return fallback;
}

/** A preview response only applies if the account it was read for is still the selected one. */
export function isStalePreview(requestedMemberId: number, currentMemberId: number | null): boolean {
  return requestedMemberId !== currentMemberId;
}

/** A refunds-only file is still worth importing. */
export function canImport(stats: AmazonPreviewStats): boolean {
  return stats.items > 0 || stats.refunds > 0;
}

/** Every Amazon query is keyed "amazon-…" first. */
export function isAmazonQueryKey(key: readonly unknown[]): boolean {
  return typeof key[0] === "string" && key[0].startsWith("amazon-");
}

/** Refresh everything Amazon after an import, delete, re-assign or re-match. */
export function invalidateAmazonQueries(qc: QueryClient): Promise<void> {
  return qc.invalidateQueries({ predicate: (q) => isAmazonQueryKey(q.queryKey) });
}
