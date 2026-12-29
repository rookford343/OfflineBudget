// The Spending chart's synthetic "Everything else" band has no category row of
// its own; it stands for the tail the backend folded together. Drilling into
// it must query the real ids behind it -- the sentinel never goes to the API.
export const OTHER_BAND_ID = -1;

export type DrillIds = { categoryId: number } | { categoryIds: number[] };

export function drillIds(
  row: { month?: string; collapsed_category_ids?: number[] } | undefined,
  categoryId: number,
): DrillIds | null {
  if (categoryId !== OTHER_BAND_ID) return { categoryId };
  const ids = row?.collapsed_category_ids ?? [];
  return ids.length > 0 ? { categoryIds: ids } : null;
}
