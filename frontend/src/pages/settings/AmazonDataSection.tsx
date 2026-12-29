import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw, ShoppingBag, Trash2 } from "lucide-react";
import { amazonApi, householdMembersApi } from "../../api";
import { parseServerDateTime } from "../../lib/utils";

interface ImportRow {
  id: number;
  member_id: number;
  member_name: string;
  imported_at: string;
  rows_added: number;
  rows_updated: number;
  rows_skipped: number;
  matched_shipments: number;
  unmatched_shipments: number;
}

function matchedPercent(r: ImportRow): string {
  const total = r.matched_shipments + r.unmatched_shipments;
  return total === 0 ? "—" : `${Math.round((r.matched_shipments / total) * 100)}%`;
}

export default function AmazonDataSection() {
  const qc = useQueryClient();
  const { data: imports = [] } = useQuery<ImportRow[]>({ queryKey: ["amazon-imports"], queryFn: amazonApi.imports });
  const { data: members = [] } = useQuery<any[]>({ queryKey: ["household-members"], queryFn: householdMembersApi.list });
  const [confirmId, setConfirmId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  function refresh() {
    for (const key of ["amazon-imports", "amazon-last-import", "amazon-summary", "amazon-items"]) {
      qc.invalidateQueries({ queryKey: [key] });
    }
    qc.invalidateQueries({ queryKey: ["household-members"] });
  }
  const fail = (fallback: string) => (e: any) => { setNotice(null); setError(e?.response?.data?.detail ?? fallback); };

  const reassignMut = useMutation({
    mutationFn: ({ id, memberId }: { id: number; memberId: number }) => amazonApi.reassign(id, memberId),
    onSuccess: () => { setError(null); refresh(); },
    onError: fail("Couldn't change the person"),
  });
  const removeMut = useMutation({
    mutationFn: (id: number) => amazonApi.remove(id),
    onSuccess: () => { setError(null); setConfirmId(null); refresh(); },
    onError: fail("Couldn't delete that import"),
  });
  const rematchMut = useMutation({
    mutationFn: () => amazonApi.rematch(),
    onSuccess: () => { setError(null); setNotice("Matching refreshed."); refresh(); },
    onError: fail("Couldn't re-match"),
  });

  return (
    <div className="card">
      <div className="flex items-center justify-between mb-2 gap-2">
        <h3 className="font-semibold text-gray-900 dark:text-gray-100 flex items-center gap-2">
          <ShoppingBag size={16} className="text-indigo-500" /> Amazon data
        </h3>
        <button onClick={() => rematchMut.mutate()} disabled={rematchMut.isPending || imports.length === 0} className="btn-secondary btn-sm text-xs px-3 py-1.5">
          <RefreshCw size={14} /> {rematchMut.isPending ? "Matching…" : "Re-match all"}
        </button>
      </div>
      <p className="text-xs text-gray-500 dark:text-gray-400 mb-4">
        Imported Amazon order history stays on this machine and is context only: it never changes a budget figure. Deleting an import removes its items.
      </p>
      {error && <p className="text-sm text-red-600 mb-3" role="alert">{error}</p>}
      {notice && <p className="text-sm text-green-600 mb-3">{notice}</p>}
      {imports.length === 0 ? (
        <p className="text-sm text-gray-400">No Amazon imports yet. Add one from Spending → Amazon.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="border-b border-gray-100 dark:border-gray-700">
                <th className="text-left py-2 text-gray-500 font-medium pr-4">Person</th>
                <th className="text-left py-2 text-gray-500 font-medium pr-4">Imported</th>
                <th className="text-right py-2 text-gray-500 font-medium pr-4">Items added</th>
                <th className="text-right py-2 text-gray-500 font-medium pr-4">Matched</th>
                <th className="text-right py-2 text-gray-500 font-medium">Actions</th>
              </tr>
            </thead>
            <tbody>
              {imports.map((r) => (
                <tr key={r.id} className="border-b border-gray-50 dark:border-gray-700/50">
                  <td className="py-2 pr-4 text-gray-700 dark:text-gray-300">
                    <select
                      aria-label={`Change person for import ${r.id}`}
                      className="input text-xs w-auto py-1"
                      value={r.member_id}
                      disabled={reassignMut.isPending}
                      onChange={(e) => reassignMut.mutate({ id: r.id, memberId: Number(e.target.value) })}
                    >
                      {members.map((m: any) => <option key={m.id} value={m.id}>{m.name}</option>)}
                    </select>
                  </td>
                  <td className="py-2 pr-4 text-gray-500 whitespace-nowrap">
                    {parseServerDateTime(r.imported_at).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" })}
                  </td>
                  <td className="py-2 pr-4 text-right text-gray-700 dark:text-gray-300">{r.rows_added}</td>
                  <td className="py-2 pr-4 text-right text-gray-700 dark:text-gray-300">{matchedPercent(r)}</td>
                  <td className="py-2 text-right whitespace-nowrap">
                    {confirmId === r.id ? (
                      <span className="inline-flex items-center gap-2">
                        <span className="text-red-600">Delete this import?</span>
                        <button onClick={() => removeMut.mutate(r.id)} disabled={removeMut.isPending} className="text-red-600 font-medium">Yes, delete</button>
                        <button onClick={() => setConfirmId(null)} className="text-gray-500">Cancel</button>
                      </span>
                    ) : (
                      <button onClick={() => { setError(null); setConfirmId(r.id); }} className="btn-ghost p-1.5 text-red-400 hover:bg-red-50" title="Delete import">
                        <Trash2 size={14} />
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
