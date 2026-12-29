import { describe, expect, test } from "bun:test";
import { defaultSince, isStalePreview, previewSentence, uploadErrorMessage } from "./amazonImport";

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
    expect(previewSentence({ ...stats, orders: 0, items: 0, new_items: 0, existing_items: 0, first_date: null, last_date: null, total: "0" }))
      .toBe("No orders found in this file.");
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
