import { describe, expect, test } from "bun:test";
import { calendarGrid, lightestPart, noSpendLine, patternHeadline, quietHeadline, shade, yearMonths } from "./calendarGrid";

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

describe("yearMonths", () => {
  test("12 months with day counts incl. leap Feb", () => {
    const m = yearMonths(2028);
    expect(m.length).toBe(12);
    expect(m[1]).toEqual({ month: 2, name: "February", days: 29 });
    expect(yearMonths(2026)[1].days).toBe(28);
    expect(m[11].days).toBe(31);
  });
});

describe("patternHeadline", () => {
  const wk = (big: number[]) =>
    ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"].map((name, i) => ({
      weekday: i, name, big_days: big[i], share: 0,
    }));
  test("names the weekday with most big days and rounded share", () => {
    const w = wk([1, 1, 1, 1, 1, 2, 3]).map((x) => ({ ...x, share: x.big_days / 10 }));
    w[6].share = 0.3149;
    expect(patternHeadline(w)).toBe("Saturdays are your biggest days — 31% of big-spend days");
  });
  test("null when no big days", () => {
    expect(patternHeadline(wk([0, 0, 0, 0, 0, 0, 0]))).toBeNull();
    expect(patternHeadline([])).toBeNull();
  });
  test("tie goes to earliest weekday", () => {
    const w = wk([0, 0, 2, 0, 0, 0, 2]).map((x) => ({ ...x, share: x.big_days / 4 }));
    expect(patternHeadline(w)).toBe("Tuesdays are your biggest days — 50% of big-spend days");
  });
});

describe("quiet-day helpers", () => {
  const names = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  const wk = names.map((name, weekday) => ({ weekday, name, avg_spend: String(10 + weekday) }));
  const money = (v: number) => `$${v.toFixed(2)}`;
  test("quietHeadline names the lightest weekday with the backend avg, formatted by the caller", () => {
    expect(quietHeadline(wk, [4, 1], money)).toBe("Thursdays are your lightest days — about $14.00 on an average Thursday");
  });
  test("quietHeadline null without quiet weekdays or a matching row", () => {
    expect(quietHeadline(wk, [], money)).toBeNull();
    expect(quietHeadline([], [3], money)).toBeNull();
  });
  test("quietHeadline passes masked formatting through", () => {
    expect(quietHeadline(wk, [0], () => "••••")).toBe("Sundays are your lightest days — about •••• on an average Sunday");
  });
  test("lightestPart picks the lowest avg_spend, earliest on ties", () => {
    const parts = [
      { label: "1–7", avg_spend: "20.00" }, { label: "8–14", avg_spend: "12.50" },
      { label: "15–21", avg_spend: "12.50" }, { label: "22–end", avg_spend: "30.00" },
    ];
    expect(lightestPart(parts)).toEqual({ label: "8–14", avg: 12.5 });
    expect(lightestPart([])).toBeNull();
  });
  test("noSpendLine pluralizes", () => {
    expect(noSpendLine(1)).toBe("1 no-spend day in the last 12 months");
    expect(noSpendLine(87)).toBe("87 no-spend days in the last 12 months");
  });
});
