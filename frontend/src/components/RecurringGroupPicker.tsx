import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Layers } from "lucide-react";
import { categoriesApi } from "../api";

/** "Choose groups": checklist of every expense category. A checked category
 *  becomes a collapsible group of the items filed directly on it (no parent
 *  rollup). Subcategories sit under their parent's name as a small heading;
 *  the parent is itself checkable since items can be filed on it. */
export default function RecurringGroupPicker() {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const { data: categories = [] } = useQuery<any[]>({ queryKey: ["categories"], queryFn: categoriesApi.list });
  const byName = (a: any, b: any) => String(a.name).localeCompare(String(b.name));
  const expense = categories.filter((c: any) => c.type === "expense");
  const ids = new Set(expense.map((c: any) => c.id));
  // Top-level categories, plus any child whose parent is missing/non-expense.
  const tops = expense.filter((c: any) => !c.parent_id || !ids.has(c.parent_id)).sort(byName);
  const sections = tops.map((p: any) => ({
    parent: p,
    children: expense.filter((c: any) => c.parent_id === p.id).sort(byName),
  }));
  const mut = useMutation({
    mutationFn: ({ id, on }: { id: number; on: boolean }) => categoriesApi.update(id, { recurring_group: on }),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["categories"] });
      qc.invalidateQueries({ queryKey: ["recurring-breakdown"] });
    },
  });

  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="btn-secondary whitespace-nowrap"
      >
        <Layers size={14} /> Choose groups
      </button>
      {open && (
        <div className="card mt-2">
          <p className="mb-2 text-xs text-gray-500 dark:text-gray-400">
            Checked categories fold into one collapsible header on the lists below.
          </p>
          {mut.isError && (
            <p role="alert" className="mb-2 text-xs text-red-600 dark:text-red-400">Could not save that change.</p>
          )}
          {sections.length === 0 ? (
            <p className="text-sm text-gray-400">No expense categories yet</p>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2">
              {sections.map(({ parent, children }) => (
                <div key={parent.id}>
                  {children.length > 0 && (
                    <p className="mb-1 text-xs font-medium uppercase tracking-wide text-gray-400">{parent.name}</p>
                  )}
                  <ul className="grid gap-1">
                    {[parent, ...children].map((c: any) => (
                      <li key={c.id}>
                        <label className="flex min-h-[2.25rem] cursor-pointer items-center gap-2 text-sm text-gray-800 dark:text-gray-200">
                          <input
                            type="checkbox"
                            checked={!!c.recurring_group}
                            onChange={(e) => { if (!mut.isPending) mut.mutate({ id: c.id, on: e.target.checked }); }}
                          />
                          <span className="truncate">{c.name}</span>
                        </label>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
