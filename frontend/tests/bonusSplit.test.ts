import { describe, expect, test } from "bun:test";
import { describePayoutPreview, describeSplit, splitBonus, type AllocationStep } from "../src/lib/bonusSplit";

const fixed = (account_id: number, value: string, round_to: string | null = null): AllocationStep =>
  ({ account_id, kind: "fixed", value, round_to });
const percent = (account_id: number, value: string, round_to: string | null = null): AllocationStep =>
  ({ account_id, kind: "percent", value, round_to });
const rest = (account_id: number, round_to: string | null = null): AllocationStep =>
  ({ account_id, kind: "rest", value: null, round_to });

describe("splitBonus", () => {
  test("the help-text example: fixed then rest, rounded down", () => {
    // $25,000 to Money Market, the rest to Savings rounded down to $1,000.
    const steps = [fixed(1, "25000"), rest(2, "1000")];
    const legs = splitBonus(48656, steps, null, null);
    expect(legs).toEqual([
      { account_id: 1, amount: 25000 },
      { account_id: 2, amount: 23000 },
    ]);
    const moved = legs.reduce((sum, l) => sum + l.amount, 0);
    expect(48656 - moved).toBeCloseTo(656, 5); // left in checking
  });

  test("shortfall: bonus can't cover the fixed steps, all of it goes to the shortfall account rounded down", () => {
    const steps = [fixed(1, "25000")];
    const legs = splitBonus(20500, steps, 3, "1000");
    expect(legs).toEqual([{ account_id: 3, amount: 20000 }]);
  });

  test("no shortfall account configured: the fixed step just clamps to what's there", () => {
    const steps = [fixed(1, "25000")];
    const legs = splitBonus(20500, steps, null, null);
    expect(legs).toEqual([{ account_id: 1, amount: 20500 }]);
  });

  test("percent then rest: percent is of the total, rest takes what's left", () => {
    // 50% of a 10,050 bonus, rounded down to $100, then the rest (no rounding).
    const steps = [percent(1, "50", "100"), rest(2)];
    const legs = splitBonus(10050, steps, null, null);
    expect(legs).toEqual([
      { account_id: 1, amount: 5000 },
      { account_id: 2, amount: 5050 },
    ]);
  });

  test("never moves more than the total, even when percent steps overlap past 100%", () => {
    const steps = [percent(1, "60"), percent(2, "60")];
    const legs = splitBonus(1000, steps, null, null);
    const moved = legs.reduce((sum, l) => sum + l.amount, 0);
    expect(moved).toBeLessThanOrEqual(1000);
    expect(legs).toEqual([
      { account_id: 1, amount: 600 },
      { account_id: 2, amount: 400 }, // clamped: 60% of 1000 would be 600, only 400 remains
    ]);
  });

  test("a zero amount step is skipped entirely", () => {
    const steps = [fixed(1, "25000"), percent(2, "0"), rest(3)];
    const legs = splitBonus(30000, steps, null, null);
    expect(legs).toEqual([
      { account_id: 1, amount: 25000 },
      { account_id: 3, amount: 5000 },
    ]);
  });
});

describe("describeSplit", () => {
  const names: Record<number, string> = { 1: "Money Market", 2: "Savings" };
  const nameOf = (id: number) => names[id] ?? "that account";
  const fmt = (n: number) => `$${n.toFixed(2)}`;

  test("renders the full sentence with a remainder left in checking", () => {
    const legs = splitBonus(48656, [fixed(1, "25000"), rest(2, "1000")], null, null);
    expect(describeSplit(48656, legs, nameOf, fmt)).toBe(
      "$25000.00 to Money Market, $23000.00 to Savings, $656.00 stays in checking.",
    );
  });

  test("no remainder: nothing extra stays in checking", () => {
    const legs = splitBonus(45000, [fixed(1, "25000"), rest(2)], null, null);
    expect(describeSplit(45000, legs, nameOf, fmt)).toBe(
      "$25000.00 to Money Market, $20000.00 to Savings.",
    );
  });

  test("no steps configured at all: everything stays in checking", () => {
    expect(describeSplit(1000, [], nameOf, fmt)).toBe("$1000.00 stays in checking.");
  });
});

describe("keep steps and the server preview", () => {
  const money = (n: number) => `${n < 0 ? "-" : ""}$${Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2 })}`;
  const day = (d: string) => (d === "2027-09-25" ? "Sep 25, 2027" : d);
  const names = (id: number) => (id === 1 ? "Money Market" : "Savings");

  test("the client mirror holds nothing back for a keep step", () => {
    const steps: AllocationStep[] = [fixed(1, "5000"), { account_id: 9, kind: "keep", value: null, round_to: "1000" }, rest(2, "1000")];
    expect(splitBonus(14000, steps, null, null)).toEqual([
      { account_id: 1, amount: 5000 },
      { account_id: 2, amount: 9000 },
    ]);
  });

  test("the sentence names the kept amount and the low it covers", () => {
    const text = describePayoutPreview(
      {
        date: "2027-04-15", total: "14000.00",
        legs: [{ account_id: 1, amount: "5000.00" }, { account_id: 2, amount: "4000.00" }],
        keep: { account_id: 9, amount: "4000.00", need: "3900.00", reason: "covered", leftover: "1000.00", still_needed: "0.00", low_amount: "-4245.51", low_date: "2027-09-25" },
        stays: "5000.00",
      },
      names, money, day,
    );
    expect(text).toBe(
      "$5,000.00 to Money Market, $4,000.00 to Savings, $4,000.00 stays in checking to cover the low of \u2212$4,245.51 on Sep 25, 2027, $1,000.00 stays in checking.",
    );
  });

  test("a keep step with no reserve says nothing extra is kept", () => {
    const text = describePayoutPreview(
      {
        date: "2027-04-15", total: "9000.00", legs: [{ account_id: 1, amount: "9000.00" }],
        keep: { account_id: 9, amount: "0.00", need: "0.00", reason: "not_needed", leftover: "0.00", still_needed: "0.00", low_amount: "3500.00", low_date: "2027-09-25" },
        stays: "0.00",
      },
      names, money, day,
    );
    expect(text).toBe("$9,000.00 to Money Market, nothing extra is kept, since the low of $3,500.00 on Sep 25, 2027 stays above your cushion.");
  });
  test("a partly covered low says what was needed and why it fell short", () => {
    const text = describePayoutPreview(
      {
        date: "2027-04-15", total: "14000.00", legs: [{ account_id: 1, amount: "5000.00" }],
        keep: { account_id: 9, amount: "9000.00", need: "9600.00", reason: "partial", leftover: "0.00", still_needed: "600.00", low_amount: "-8600.00", low_date: "2027-09-25" },
        stays: "9000.00",
      },
      names, money, day,
    );
    expect(text).toBe(
      "$5,000.00 to Money Market, $9,000.00 stays in checking toward the low of \u2212$8,600.00 on Sep 25, 2027, which needs $9,600.00 in all; $600.00 isn't covered (the bonus is too small, or the steps before the keep step take the rest).",
    );
  });

  test("a partial keep with nothing left to keep says so", () => {
    const text = describePayoutPreview(
      {
        date: "2027-04-15", total: "5000.00", legs: [{ account_id: 1, amount: "5000.00" }],
        keep: { account_id: 9, amount: "0.00", need: "2000.00", reason: "partial", leftover: "0.00", still_needed: "2000.00", low_amount: "-1000.00", low_date: "2027-09-25" },
        stays: "0.00",
      },
      names, money, day,
    );
    expect(text).toBe(
      "$5,000.00 to Money Market, nothing can be kept toward the low of \u2212$1,000.00 on Sep 25, 2027, which needs $2,000.00 in all; $2,000.00 isn't covered (the bonus is too small, or the steps before the keep step take the rest).",
    );
  });

  test("the shortfall rule keeps nothing and says that is why", () => {
    const text = describePayoutPreview(
      {
        date: "2027-04-15", total: "14000.00", legs: [{ account_id: 2, amount: "14000.00" }],
        keep: { account_id: 9, amount: "0.00", need: "0.00", reason: "shortfall_rule", leftover: "0.00", still_needed: "0.00", low_amount: null, low_date: null },
        stays: "0.00",
      },
      names, money, day,
    );
    expect(text).toBe(
      "$14,000.00 to Savings, nothing extra is kept: the bonus is below your fixed steps, so the shortfall rule sends it all to the shortfall account.",
    );
  });

  test("the leftover in checking is the server's figure, not arithmetic on the page", () => {
    const text = describePayoutPreview(
      {
        date: "2027-04-15", total: "14000.00", legs: [{ account_id: 1, amount: "5500.00" }, { account_id: 2, amount: "4000.00" }],
        // stays 4,500 = 4,000 kept + 500 leftover; a deliberately odd leftover proves it is printed as given.
        keep: { account_id: 9, amount: "4000.00", need: "3100.00", reason: "covered", leftover: "512.00", still_needed: "0.00", low_amount: "-2100.00", low_date: "2027-09-25" },
        stays: "4500.00",
      },
      names, money, day,
    );
    expect(text).toContain("$512.00 stays in checking.");
  });
});
