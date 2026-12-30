import { describe, expect, test } from "bun:test";
import { splitGrouped } from "./recurringGroups";

const it = (id: number) => ({ id });
const g = (list: string, category_id: number, name: string, item_ids: number[]) => ({
  list, category_id, name, monthly: "1.00", item_ids,
});

describe("splitGrouped", () => {
  test("no groups: everything is rest", () => {
    const r = splitGrouped([it(1), it(2)], [], "checking");
    expect(r.groups).toEqual([]);
    expect(r.rest.map((i) => i.id)).toEqual([1, 2]);
  });
  test("keeps backend group order and item order from the list", () => {
    const lg = [g("checking", 9, "Subs", [3, 1]), g("checking", 4, "Home", [2])];
    const r = splitGrouped([it(1), it(2), it(3), it(4)], lg, "checking");
    expect(r.groups.map((x) => x.category_id)).toEqual([9, 4]);
    expect(r.groups[0].items.map((i) => i.id)).toEqual([1, 3]);
    expect(r.groups[0].name).toBe("Subs");
    expect(r.groups[0].monthly).toBe("1.00");
    expect(r.rest.map((i) => i.id)).toEqual([4]);
  });
  test("only groups for the requested list", () => {
    const lg = [g("checking", 9, "Subs", [1]), g("card", 9, "Subs", [2])];
    const r = splitGrouped([it(2), it(3)], lg, "card");
    expect(r.groups.length).toBe(1);
    expect(r.groups[0].items.map((i) => i.id)).toEqual([2]);
    expect(r.rest.map((i) => i.id)).toEqual([3]);
  });
  test("group whose items are absent from the list is dropped", () => {
    const r = splitGrouped([it(5)], [g("checking", 9, "Subs", [1])], "checking");
    expect(r.groups).toEqual([]);
    expect(r.rest.map((i) => i.id)).toEqual([5]);
  });
});
