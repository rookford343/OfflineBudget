import { describe, expect, test } from "bun:test";
import { cumulative, pacePoints, paceLabel, vsAveragePct, projection } from "./spendingPace";

function month(year: number, m: number, days: number, each = 1) {
  return Array.from({ length: days }, (_, i) => ({
    date: `${year}-${String(m).padStart(2, "0")}-${String(i + 1).padStart(2, "0")}`,
    total: each,
  }));
}

describe("cumulative", () => {
  test("running sum per day", () => {
    expect(cumulative([{ date: "d1", total: 5 }, { date: "d2", total: 0 }, { date: "d3", total: 10 }])).toEqual([5, 5, 15]);
  });
});

describe("pacePoints", () => {
  const cur = month(2027, 2, 28);
  const prev = month(2027, 1, 31);
  const pts = pacePoints(cur, prev, 10);

  test("one entry per day up to the longer month", () => {
    expect(pts.length).toBe(31);
    expect(pts[0].day).toBe(1);
    expect(pts[30].day).toBe(31);
  });
  test("current stops after today, previous runs the full prior month", () => {
    expect(pts[9].current).toBe(10);
    expect(pts[10].current).toBeUndefined();
    expect(pts[30].previous).toBe(31);
  });
  test("previous stops at the prior month's length", () => {
    const short = pacePoints(month(2027, 3, 31), month(2027, 2, 28), 31);
    expect(short[27].previous).toBe(28);
    expect(short[28].previous).toBeUndefined();
    expect(short[30].current).toBe(31);
  });
});

describe("projection", () => {
  test("null when nothing spent", () => {
    expect(projection(0, 1, 31, 500, "Jan")).toBeNull();
  });
  test("less than last month", () => {
    const p = projection(300, 10, 30, 1000, "Nov")!;
    expect(p.projected).toBe(900);
    expect(p.diff).toBe(-100);
    expect(p.label).toContain("less");
    expect(p.label).toContain("Nov");
  });
  test("more than last month", () => {
    const p = projection(300, 10, 30, 800, "Nov")!;
    expect(p.diff).toBe(100);
    expect(p.label).toContain("more");
  });
});

describe("paceLabel", () => {
  test("no spending yet when nothing spent", () => {
    expect(paceLabel(0, null)).toEqual({ text: "No spending yet", tone: "neutral" });
  });
  test("nothing when spent but no projection", () => {
    expect(paceLabel(50, null)).toBeNull();
  });
  test("projection label and tone", () => {
    const less = projection(300, 10, 30, 1000, "Nov")!;
    expect(paceLabel(300, less)).toEqual({ text: less.label, tone: "less" });
    const more = projection(300, 10, 30, 800, "Nov")!;
    expect(paceLabel(300, more)?.tone).toBe("more");
  });
});

describe("vsAveragePct", () => {
  test("rounds percent above average", () => {
    expect(vsAveragePct(846, 612)).toBe(38);
  });
  test("negative when below", () => {
    expect(vsAveragePct(300, 400)).toBe(-25);
  });
  test("null without a usable average", () => {
    expect(vsAveragePct(5, null)).toBeNull();
    expect(vsAveragePct(5, 0)).toBeNull();
  });
});
