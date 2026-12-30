import { describe, expect, test } from "bun:test";
import { calendarGrid, shade } from "./calendarGrid";

describe("calendarGrid", () => {
  test("Feb 2026 starts on a Sunday and has 28 cells", () => {
    const g = calendarGrid(2026, 2);
    expect(g.length).toBe(28);
    expect(g[0]).toBe(1);
  });
  test("Dec 2026 has 2 leading blanks and pads to a full week", () => {
    const g = calendarGrid(2026, 12);
    expect(g[0]).toBeNull();
    expect(g[1]).toBeNull();
    expect(g[2]).toBe(1);
    expect(g.length % 7).toBe(0);
    expect(g.filter((c) => c !== null).length).toBe(31);
  });
});

describe("shade", () => {
  test("zero max gives zero", () => expect(shade(0, 0)).toBe(0));
  test("half", () => expect(shade(50, 100)).toBe(0.5));
  test("clamped to 0..1", () => {
    expect(shade(200, 100)).toBe(1);
    expect(shade(-5, 100)).toBe(0);
  });
});
