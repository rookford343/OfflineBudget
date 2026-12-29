import { describe, expect, test } from "bun:test";
import { reviewKeyAction, categoryLabel, currentReviewItem, monthFigures, reviewPosition, selectedMonth, stackRows, tooltipEntries, type AmazonSummary } from "./amazonSummary";

const summary: AmazonSummary = {
  months: [
    {
      month: "2026-10", total: "30.00", refunds: "0.00",
      by_member: [{ member_id: 1, name: "Ann", total: "20.00" }, { member_id: 2, name: "Bo", total: "10.00" }],
      by_type: [{ category_id: 5, name: "Pets", color: "#112233", total: "25.00" }, { category_id: null, name: "Untyped", color: null, total: "5.00" }], wants_total: "0",
    },
    { month: "2026-11", total: "-4.00", refunds: "4.00", by_member: [], by_type: [], wants_total: "0" },
    {
      month: "2026-12", total: "8.00", refunds: "0.00",
      by_member: [{ member_id: 2, name: "Bo", total: "8.00" }],
      by_type: [{ category_id: 7, name: "Books", color: null, total: "8.00" }], wants_total: "0",
    },
  ],
  members: [
    { member_id: 1, name: "Ann", total: "20.00", monthly_average: null, last_import_date: null },
    { member_id: 2, name: "Bo", total: "18.00", monthly_average: "9.00", last_import_date: "2026-12-01" },
  ],
  coverage: { amazon_charges_total: "0", explained_total: "0", percent: "0", unmatched: [] },
  wants_total: "0",
  wants_monthly_average: null,
};

describe("stackRows", () => {
  test("by person: one key per member, in member order, with distinct colors", () => {
    const { rows, keys } = stackRows(summary, "member");
    expect(keys.map((k) => k.label)).toEqual(["Ann", "Bo"]);
    expect(new Set(keys.map((k) => k.color)).size).toBe(2);
    expect(rows[0]).toMatchObject({ month: "2026-10", [keys[0].key]: 20, [keys[1].key]: 10 });
    expect(rows[2][keys[0].key]).toBe(0);
  });

  test("by type: union of types across months, untyped keyed separately", () => {
    const { rows, keys } = stackRows(summary, "type");
    expect(keys.map((k) => k.label)).toEqual(["Pets", "Untyped", "Books"]);
    expect(keys[0].color).toBe("#112233");
    expect(rows[0][keys[1].key]).toBe(5);
    expect(rows[2][keys[2].key]).toBe(8);
    expect(rows[2][keys[0].key]).toBe(0);
  });

  test("a refunds-only month yields zeros for every key in both modes", () => {
    for (const mode of ["member", "type"] as const) {
      const { rows, keys } = stackRows(summary, mode);
      for (const k of keys) expect(rows[1][k.key]).toBe(0);
      expect(rows[1].month).toBe("2026-11");
    }
  });

  test("keys are identical for every row", () => {
    const { rows, keys } = stackRows(summary, "type");
    for (const r of rows) expect(Object.keys(r).filter((k) => k !== "month").sort()).toEqual(keys.map((k) => k.key).sort());
  });

  test("empty summary yields no rows or keys", () => {
    const { rows, keys } = stackRows({ ...summary, months: [], members: [] }, "member");
    expect(rows).toEqual([]);
    expect(keys).toEqual([]);
  });
});

describe("selectedMonth", () => {
  const rows = [{ month: "2026-10" }, { month: "2026-11" }];
  test("keeps a pick made for the current range that is still charted", () => {
    expect(selectedMonth({ month: "2026-11", range: "r1" }, "r1", rows)).toBe("2026-11");
  });
  test("drops the pick once the range changes", () => {
    expect(selectedMonth({ month: "2026-11", range: "r1" }, "r2", rows)).toBeNull();
  });
  test("drops a month that is no longer in the chart", () => {
    expect(selectedMonth({ month: "2026-09", range: "r1" }, "r1", rows)).toBeNull();
  });
  test("nothing picked", () => {
    expect(selectedMonth(null, "r1", rows)).toBeNull();
  });
});

describe("tooltipEntries", () => {
  test("drops zero rows and sorts by amount desc", () => {
    const r = tooltipEntries([
      { name: "A", value: 5, color: "#111" },
      { name: "B", value: 0, color: "#222" },
      { name: "C", value: 12.5, color: "#333" },
      { name: "D", value: "3", color: "#444" },
    ]);
    expect(r.map((e) => e.name)).toEqual(["C", "A", "D"]);
  });
  test("empty or missing payload gives no rows", () => {
    expect(tooltipEntries(undefined)).toEqual([]);
  });
});

describe("monthFigures", () => {
  test("returns the backend total and wants for a month, null for an unknown one", () => {
    const s2 = { ...summary, months: summary.months.map((m) => ({ ...m, wants_total: m.month === "2026-10" ? "12.00" : "0" })) };
    expect(monthFigures(s2, "2026-10")).toEqual({ total: "30.00", wants: "12.00" });
    expect(monthFigures(s2, "2030-01")).toBeNull();
    expect(monthFigures(s2, null)).toBeNull();
  });
});

describe("categoryLabel", () => {
  const flat = [
    { id: 1, name: "Household", parent_id: null, parentName: null },
    { id: 2, name: "Home", parent_id: 1, parentName: "Household" },
  ];
  test("child shows Parent › Child, top-level just its name, unknown falls back", () => {
    expect(categoryLabel(flat, 2)).toBe("Household › Home");
    expect(categoryLabel(flat, 1)).toBe("Household");
    expect(categoryLabel(flat, 99)).toBe("#99");
  });
});

describe("untyped review queue", () => {
  const items = [{ id: 1 }, { id: 2 }, { id: 3 }];
  test("current is the first item not skipped; none when all skipped or empty", () => {
    expect(currentReviewItem(items, new Set())?.id).toBe(1);
    expect(currentReviewItem(items, new Set([1]))?.id).toBe(2);
    expect(currentReviewItem(items, new Set([1, 2, 3]))).toBeNull();
    expect(currentReviewItem([], new Set())).toBeNull();
  });
  test("progress counts saved/propagated and skipped as done", () => {
    expect(reviewPosition(87, 87, 0)).toBe(1);
    expect(reviewPosition(87, 75, 0)).toBe(13); // 12 handled (some by ASIN propagation)
    expect(reviewPosition(10, 8, 1)).toBe(4);
    expect(reviewPosition(10, 0, 0)).toBe(10); // clamped
  });
});

describe("reviewKeyAction", () => {
  const k = (key: string, tag: string, editable = false) => reviewKeyAction({ key, tag, editable });
  test("Enter saves from the card, its select or plain focus; not from buttons, inputs, textareas, editables", () => {
    expect(k("Enter", "DIV")).toBe("save");
    expect(k("Enter", "SELECT")).toBe("save");
    expect(k("Enter", "BUTTON")).toBeNull();
    expect(k("Enter", "INPUT")).toBeNull();
    expect(k("Enter", "TEXTAREA")).toBeNull();
    expect(k("Enter", "DIV", true)).toBeNull();
  });
  test("ArrowRight skips only from plain focus, never from form fields", () => {
    expect(k("ArrowRight", "DIV")).toBe("skip");
    expect(k("ArrowRight", "BUTTON")).toBe("skip");
    for (const tag of ["SELECT", "INPUT", "TEXTAREA"]) expect(k("ArrowRight", tag)).toBeNull();
    expect(k("ArrowRight", "DIV", true)).toBeNull();
    expect(k("a", "DIV")).toBeNull();
  });
});
