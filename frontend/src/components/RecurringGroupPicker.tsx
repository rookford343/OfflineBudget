import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Layers } from "lucide-react";
import { categoriesApi } from "../api";

/** "Choose groups": checklist of top-level expense categories. A checked
 *  category becomes a collapsible group on the Recurring lists. Only
 *  top-level categories are listed (the backend rejects the flag on children). */
export default function RecurringGroupPicker() {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const { data: categories = [] } = useQuery<any[]>({ queryKey: ["categories"], queryFn: categoriesApi.list });
  const top = categories
    .filter((c: any) => !c.parent_id && c.type === "expense")
    .sort((a: any, b: any) => String(a.name).localeCompare(String(b.name)));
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
          {top.length === 0 ? (
            <p className="text-sm text-gray-400">No expense categories yet</p>
          ) : (
            <ul className="grid gap-1 sm:grid-cols-2">
              {top.map((c: any) => (
                <li key={c.id}>
                  <label className="flex min-h-[2.25rem] cursor-pointer items-center gap-2 text-sm text-gray-800 dark:text-gray-200">
                    <input
                      type="checkbox"
                      checked={!!c.recurring_group}
                      disabled={mut.isPending}
                      onChange={(e) => mut.mutate({ id: c.id, on: e.target.checked })}
                    />
                    <span className="truncate">{c.name}</span>
                  </label>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
