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
