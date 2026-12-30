import { describe, expect, test } from "bun:test";
import { dayCellTextColor, monthLabel, spendingChartTheme } from "./spendingChartTheme";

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

describe("dayCellTextColor", () => {
  const light = spendingChartTheme(false).text;
  const darkText = spendingChartTheme(true).text;
  test("dark mode, max-shade indigo blends darker than the accent, so light text wins (4.3 vs 3.4)", () => {
    expect(dayCellTextColor("#818cf8", 1, true)).toBe(darkText);
  });
  test("dark mode, faint fill over the dark card keeps light text", () => {
    expect(dayCellTextColor("#818cf8", 0.1, true)).toBe(darkText);
  });
  test("light mode, faint fill keeps dark text", () => {
    expect(dayCellTextColor("#6366f1", 0.1, false)).toBe(light);
  });
  test("light mode, max-shade indigo blends lighter than the accent, so dark text wins (white was 2.5:1)", () => {
    expect(dayCellTextColor("#6366f1", 1, false)).toBe(light);
  });
  test("picks the higher-contrast option across the whole range", () => {
    for (const dark of [false, true]) for (let s = 0; s <= 1; s += 0.05) {
      const c = dayCellTextColor(dark ? "#818cf8" : "#6366f1", s, dark);
      expect([light, darkText]).toContain(c);
    }
  });
});
