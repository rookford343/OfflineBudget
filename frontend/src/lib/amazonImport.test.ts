import { describe, expect, test } from "bun:test";
import { QueryClient } from "@tanstack/react-query";
import { canImport, defaultSince, invalidateAmazonQueries, isAmazonQueryKey, isStalePreview, previewSentence, uploadErrorMessage } from "./amazonImport";

const stats = {
  orders: 12, items: 20, refunds: 1, new_items: 15, existing_items: 5,
  first_date: "2026-01-03", last_date: "2026-11-20", total: "345.60",
};

describe("defaultSince", () => {
  test("returns the last order date as-is", () => {
    expect(defaultSince("2026-11-20")).toBe("2026-11-20");
  });
  test("null when there is no previous import", () => {
    expect(defaultSince(null)).toBeNull();
  });
});

describe("previewSentence", () => {
  test("describes orders, items, total, range and new/existing", () => {
    expect(previewSentence(stats)).toBe(
      "12 orders, 20 items, $345.60 from 2026-01-03 to 2026-11-20 — 15 new, 5 already imported.",
    );
  });
  test("singular forms", () => {
    expect(previewSentence({ ...stats, orders: 1, items: 1, new_items: 1, existing_items: 0 })).toContain("1 order, 1 item,");
  });
  test("empty file", () => {
    expect(previewSentence({ ...stats, orders: 0, items: 0, refunds: 0, new_items: 0, existing_items: 0, first_date: null, last_date: null, total: "0" }))
      .toBe("No orders found in this file.");
  });
  test("refunds-only file", () => {
    expect(previewSentence({ ...stats, orders: 0, items: 0, refunds: 3, new_items: 0, existing_items: 0, first_date: null, last_date: null, total: "0" }))
      .toBe("No orders in this file, 3 refunds.");
  });
  test("mentions rows older than 3 years when the server reports them", () => {
    expect(previewSentence({ ...stats, too_old: 4 })).toContain("4 older than 3 years skipped");
    expect(previewSentence({ ...stats, too_old: 0 })).not.toContain("older than 3 years");
  });

  test("mentions skipped rows when the server reports them", () => {
    expect(previewSentence({ ...stats, skipped: 3 })).toContain("3 skipped (Whole Foods or unreadable rows)");
  });
  test("masks money when balances are hidden", () => {
    expect(previewSentence(stats, true)).not.toContain("345");
  });
});

describe("uploadErrorMessage", () => {
  test("413 is a clear too-large message", () => {
    expect(uploadErrorMessage({ response: { status: 413 } }, "x")).toMatch(/too large/i);
  });
  test("422 shows the safe detail", () => {
    expect(uploadErrorMessage({ response: { status: 422, data: { detail: "No order history found" } } }, "x")).toBe("No order history found");
  });
  test("falls back", () => {
    expect(uploadErrorMessage({}, "Preview failed")).toBe("Preview failed");
  });
});

describe("isStalePreview", () => {
  test("same member is fresh", () => expect(isStalePreview(3, 3)).toBe(false));
  test("switched member is stale", () => expect(isStalePreview(3, 4)).toBe(true));
  test("no member selected is stale", () => expect(isStalePreview(3, null)).toBe(true));
});

describe("canImport", () => {
  test("needs at least one item or refund", () => {
    expect(canImport({ ...stats, items: 0, refunds: 0 })).toBe(false);
    expect(canImport({ ...stats, items: 0, refunds: 2 })).toBe(true);
    expect(canImport({ ...stats, items: 3, refunds: 0 })).toBe(true);
  });
});

describe("Amazon query invalidation", () => {
  test("matches every amazon- key and nothing else", () => {
    expect(isAmazonQueryKey(["amazon-summary", "2026-01-01", "2026-12-31"])).toBe(true);
    expect(isAmazonQueryKey(["amazon-rules"])).toBe(true);
    expect(isAmazonQueryKey(["household-members"])).toBe(false);
    expect(isAmazonQueryKey(["spending-amazon"])).toBe(false);
    expect(isAmazonQueryKey([42])).toBe(false);
  });
  test("invalidates all amazon queries, leaving others fresh", async () => {
    const qc = new QueryClient();
    for (const key of [["amazon-summary", "a", "b"], ["amazon-items", "2026-01"], ["amazon-rules"], ["categories"]]) {
      qc.setQueryData(key, 1);
    }
    await invalidateAmazonQueries(qc);
    const stale = qc.getQueryCache().getAll().filter((q) => q.state.isInvalidated).map((q) => q.queryKey[0]);
    expect(stale.sort()).toEqual(["amazon-items", "amazon-rules", "amazon-summary"]);
  });
});
