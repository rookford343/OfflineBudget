export interface ListGroup {
  list: string;
  category_id: number;
  name: string;
  monthly: string;
  item_ids: number[];
}

/** Split one Recurring list into backend-defined category groups plus the
 *  remaining items. Group order comes from the backend; items keep the order
 *  of the list passed in (so callers sort by due day first). Display only:
 *  the group's `monthly` is passed through, never summed here. */
export function splitGrouped<T extends { id: number }>(
  items: T[],
  listGroups: ListGroup[],
  list: "checking" | "card",
): { groups: { category_id: number; name: string; monthly: string; items: T[] }[]; rest: T[] } {
  const grouped = new Set<number>();
  const groups: { category_id: number; name: string; monthly: string; items: T[] }[] = [];
  for (const g of listGroups) {
    if (g.list !== list) continue;
    const ids = new Set(g.item_ids);
    const members = items.filter((i) => ids.has(i.id) && !grouped.has(i.id));
    if (members.length === 0) continue;
    members.forEach((i) => grouped.add(i.id));
    groups.push({ category_id: g.category_id, name: g.name, monthly: g.monthly, items: members });
  }
  return { groups, rest: items.filter((i) => !grouped.has(i.id)) };
}

interface PickerCategory {
  id: number;
  name: string;
  type: string;
  parent_id?: number | null;
  children?: PickerCategory[];
  [k: string]: any;
}

/** Sections for the "Choose groups" picker. `GET /categories` returns a tree
 *  (top-level rows with nested `children`), so flatten it first, then keep
 *  expense categories only. Only subcategories can be groups, so each section
 *  is a parent (heading) with its expense children (the checkable items);
 *  parents with no children are dropped. */
export function pickerSections(categories: PickerCategory[]): { parent: PickerCategory; children: PickerCategory[] }[] {
  const seen = new Set<number>();
  const flat: PickerCategory[] = [];
  for (const c of categories) {
    for (const x of [c, ...(c.children ?? [])]) {
      if (!seen.has(x.id)) { seen.add(x.id); flat.push(x); }
    }
  }
  const byName = (a: PickerCategory, b: PickerCategory) => String(a.name).localeCompare(String(b.name));
  const expense = flat.filter((c) => c.type === "expense");
  const ids = new Set(expense.map((c) => c.id));
  return expense
    .filter((c) => !c.parent_id || !ids.has(c.parent_id))
    .sort(byName)
    .map((parent) => ({ parent, children: expense.filter((c) => c.parent_id === parent.id).sort(byName) }))
    .filter((s) => s.children.length > 0);
}
