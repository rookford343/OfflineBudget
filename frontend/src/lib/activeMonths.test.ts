import { describe, expect, test } from "bun:test";
import { ALL_MONTHS, activeMonthsPayload, hasNoMonthsSelected } from "./activeMonths";

describe("activeMonthsPayload", () => {
  test("all twelve means every month (null)", () => {
    expect(activeMonthsPayload(ALL_MONTHS)).toBeNull();
  });
  test("a subset is sorted and deduped", () => {
    expect(activeMonthsPayload([11, 4, 5, 4])).toEqual([4, 5, 11]);
  });
});

describe("hasNoMonthsSelected", () => {
  test("true only when every month is deselected (the form blocks Save)", () => {
    expect(hasNoMonthsSelected([])).toBe(true);
    expect(hasNoMonthsSelected([6])).toBe(false);
    expect(hasNoMonthsSelected(ALL_MONTHS)).toBe(false);
  });
});
