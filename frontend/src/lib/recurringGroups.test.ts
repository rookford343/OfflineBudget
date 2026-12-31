import { describe, expect, test } from "bun:test";
import { pickerSections, splitGrouped } from "./recurringGroups";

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

describe("pickerSections", () => {
  const tree = [
    { id: 1, name: "Wants", type: "expense", parent_id: null, children: [
      { id: 3, name: "Subscriptions", type: "expense", parent_id: 1 },
      { id: 4, name: "Dining", type: "expense", parent_id: 1 },
    ] },
    { id: 2, name: "Necessities", type: "expense", parent_id: null, children: [] },
    { id: 6, name: "Other", type: "expense", parent_id: null, children: [] },
    { id: 5, name: "Pay", type: "income", parent_id: null, children: [] },
  ];
  test("flattens the nested tree and lists subcategories under their parent", () => {
    const s = pickerSections(tree);
    expect(s.map((x) => x.parent.name)).toEqual(["Wants"]);
    expect(s[0].children.map((c) => c.name)).toEqual(["Dining", "Subscriptions"]);
  });
  test("drops top-level categories with no expense subcategories", () => {
    const names = pickerSections(tree).map((x) => x.parent.name);
    expect(names).not.toContain("Necessities");
    expect(names).not.toContain("Other");
  });
  test("skips income categories", () => {
    expect(pickerSections(tree).some((x) => x.parent.name === "Pay")).toBe(false);
  });
});
