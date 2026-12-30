import { describe, expect, test } from "bun:test";
import { canOverrideBill, nextMonthlyDue } from "./billOverride";

describe("canOverrideBill", () => {
  test("monthly expense paid from checking can be restated", () => {
    expect(canOverrideBill({ type: "expense", frequency: "monthly", card_id: null })).toBe(true);
  });
  test("monthly expense charged to a card can be restated too", () => {
    expect(canOverrideBill({ type: "expense", frequency: "monthly", card_id: 7 })).toBe(true);
  });
  test("income, non-monthly and card payments cannot", () => {
    expect(canOverrideBill({ type: "income", frequency: "monthly", card_id: null })).toBe(false);
    expect(canOverrideBill({ type: "expense", frequency: "yearly", card_id: null })).toBe(false);
    expect(canOverrideBill({ type: "credit_card_payment", frequency: "monthly", card_id: 7 })).toBe(false);
  });
});

describe("nextMonthlyDue", () => {
  test("later this month when the day has not passed", () => {
    expect(nextMonthlyDue(20, new Date(2026, 10, 3))).toBe("2026-11-20");
  });
  test("today counts", () => {
    expect(nextMonthlyDue(3, new Date(2026, 10, 3))).toBe("2026-11-03");
  });
  test("rolls to next month, across the year end", () => {
    expect(nextMonthlyDue(5, new Date(2026, 11, 20))).toBe("2027-01-05");
  });
  test("day 0 is the last day; day 31 clamps in a short month", () => {
    expect(nextMonthlyDue(0, new Date(2026, 1, 3))).toBe("2026-02-28");
    expect(nextMonthlyDue(31, new Date(2026, 3, 3))).toBe("2026-04-30");
  });
  test("seasonal item skips off-season months, across the year end", () => {
    const apr_nov = [4, 5, 6, 7, 8, 9, 10, 11];
    expect(nextMonthlyDue(15, new Date(2026, 10, 20), apr_nov)).toBe("2027-04-15"); // Nov 20 passed -> Dec..Mar off
    expect(nextMonthlyDue(15, new Date(2027, 0, 5), apr_nov)).toBe("2027-04-15");
    expect(nextMonthlyDue(15, new Date(2027, 5, 5), apr_nov)).toBe("2027-06-15"); // in season: unchanged
  });
  test("a clamped day applies in the in-season month found", () => {
    expect(nextMonthlyDue(31, new Date(2026, 0, 5), [2])).toBe("2026-02-28");
  });
  test("null or empty season behaves year-round", () => {
    expect(nextMonthlyDue(5, new Date(2026, 11, 20), null)).toBe("2027-01-05");
    expect(nextMonthlyDue(5, new Date(2026, 11, 20), [])).toBe("2027-01-05");
  });
});
