import { describe, expect, test } from "bun:test";
import { monthLabel, spendingChartTheme } from "./spendingChartTheme";

describe("monthLabel", () => {
  test("formats a year-month key as a human label", () => {
    expect(monthLabel("2026-07")).toBe("July 2026");
    expect(monthLabel("2026-12")).toBe("December 2026");
  });
  test("returns malformed input unchanged", () => {
    expect(monthLabel("garbage")).toBe("garbage");
    expect(monthLabel("2026-13")).toBe("2026-13");
  });
});

describe("spendingChartTheme", () => {
  test("ticks are bright in dark mode and at least 12px", () => {
    const t = spendingChartTheme(true);
    expect(t.tick).toBe("#b4bcc8");
    expect(t.tickSize).toBeGreaterThanOrEqual(12);
  });
  test("light mode ticks are darker than before", () => {
    expect(spendingChartTheme(false).tick).toBe("#4b5563");
  });
});
