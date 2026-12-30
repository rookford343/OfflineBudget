import { describe, expect, test } from "bun:test";
import { activeMonthsLabel, activeMonthsPayload, isActiveInMonth } from "../src/lib/activeMonths";

describe("activeMonthsLabel", () => {
  test("year-round items have no badge", () => {
    expect(activeMonthsLabel(null)).toBe("");
    expect(activeMonthsLabel([])).toBe("");
    expect(activeMonthsLabel([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])).toBe("");
  });
  test("a contiguous run reads as a range", () => {
    expect(activeMonthsLabel([4, 5, 6, 7, 8, 9, 10, 11])).toBe("Apr–Nov");
  });
  test("a run across the year end is still a range", () => {
    expect(activeMonthsLabel([11, 12, 1, 2, 3])).toBe("Nov–Mar");
  });
  test("a single month", () => {
    expect(activeMonthsLabel([6])).toBe("Jun");
  });
  test("a scattered set falls back to a count", () => {
    expect(activeMonthsLabel([1, 3, 5, 7, 9, 11])).toBe("6 months");
  });
});

describe("activeMonthsPayload / isActiveInMonth", () => {
  test("all twelve or none sends null; otherwise sorted and unique", () => {
    expect(activeMonthsPayload([])).toBeNull();
    expect(activeMonthsPayload([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])).toBeNull();
    expect(activeMonthsPayload([6, 4, 4, 5])).toEqual([4, 5, 6]);
  });
  test("null means every month", () => {
    expect(isActiveInMonth(null, 1)).toBe(true);
    expect(isActiveInMonth([4, 5], 1)).toBe(false);
    expect(isActiveInMonth([4, 5], 5)).toBe(true);
  });
});
