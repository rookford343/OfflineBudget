import { describe, expect, test } from "bun:test";
import { OTHER_BAND_ID, drillIds } from "./stackDrill";

describe("drillIds", () => {
  const row = { month: "2026-08", collapsed_category_ids: [7, 9] };

  test("a real category drills by its own id", () => {
    expect(drillIds(row, 3)).toEqual({ categoryId: 3 });
  });

  test("the synthetic band drills by the collapsed ids, never -1", () => {
    expect(drillIds(row, OTHER_BAND_ID)).toEqual({ categoryIds: [7, 9] });
  });

  test("a synthetic band with nothing to drill into yields null", () => {
    expect(drillIds({ month: "2026-08" }, OTHER_BAND_ID)).toBeNull();
    expect(drillIds({ month: "2026-08", collapsed_category_ids: [] }, OTHER_BAND_ID)).toBeNull();
  });
});
