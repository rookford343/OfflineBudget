import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertCircle, CheckCircle, ChevronDown, ChevronRight, Upload } from "lucide-react";
import { amazonApi, householdMembersApi } from "../api";
import { defaultSince, isStalePreview, previewSentence, uploadErrorMessage, type AmazonPreviewStats } from "../lib/amazonImport";
import { useBalancesHidden } from "../store/balanceVisibility";

interface Preview {
  memberId: number;
  file_kind: string;
  items: any[];
  refunds: any[];
  stats: AmazonPreviewStats;
}
interface Result {
  rows_added: number;
  matched_shipments: number;
  unmatched_shipments: number;
}

export default function AmazonImport() {
  const qc = useQueryClient();
  const hidden = useBalancesHidden();
  const fileRef = useRef<HTMLInputElement>(null);

  const [memberChoice, setMemberChoice] = useState<number | null>(null);
  const [adding, setAdding] = useState(false);
  const [newName, setNewName] = useState("");
  const [scopeChoice, setScopeChoice] = useState<"new" | "all" | null>(null);
  const [helpChoice, setHelpChoice] = useState<boolean | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState<string | null>(null);

  const { data: members = [] } = useQuery({ queryKey: ["household-members"], queryFn: householdMembersApi.list });
  const { data: imports = [] } = useQuery({ queryKey: ["amazon-imports"], queryFn: amazonApi.imports });

  const memberId: number | null = memberChoice ?? (members[0]?.id ?? null);
  const memberRef = useRef<number | null>(null);
  memberRef.current = memberId;
  const { data: last, isPending: lastPending } = useQuery({
    queryKey: ["amazon-last-import", memberId],
    queryFn: () => amazonApi.lastImport(memberId as number),
    enabled: memberId !== null,
  });
  const lastDate: string | null = last?.order_date ?? null;
  const scope = scopeChoice ?? (lastDate ? "new" : "all");
  const helpOpen = helpChoice ?? imports.length === 0;

  function resetFile() {
    setPreview(null);
    if (fileRef.current) fileRef.current.value = "";
  }

  const addPersonMut = useMutation({
    mutationFn: (name: string) => householdMembersApi.create({ name }),
    onSuccess: (m: any) => {
      qc.invalidateQueries({ queryKey: ["household-members"] });
      setMemberChoice(m.id);
      setAdding(false);
      setNewName("");
      resetFile();
    },
    onError: (e: any) => setError(e?.response?.data?.detail ?? "Couldn't add that person"),
  });

  const previewMut = useMutation({
    mutationFn: ({ file, memberId: id }: { file: File; memberId: number }) =>
      amazonApi.preview(file, id).then((data): Preview => ({ ...data, memberId: id })),
    onSuccess: (data: Preview) => {
      if (isStalePreview(data.memberId, memberRef.current)) return;
      setPreview(data);
      setResult(null);
      setError(null);
    },
    onError: (e: any) => {
      setPreview(null);
      setError(uploadErrorMessage(e, "Couldn't read that file"));
    },
  });

  const confirmMut = useMutation({
    mutationFn: (p: Preview) =>
      amazonApi.confirm({
        member_id: p.memberId,
        since: scope === "new" ? defaultSince(lastDate) : null,
        file_kind: p.file_kind === "zip" ? "zip" : "csv",
        items: p.items,
        refunds: p.refunds,
      }),
    onSuccess: (data: Result) => {
      setResult(data);
      setError(null);
      resetFile();
      qc.invalidateQueries({ queryKey: ["amazon-imports"] });
      qc.invalidateQueries({ queryKey: ["amazon-last-import"] });
      qc.invalidateQueries({ queryKey: ["amazon-summary"] });
      qc.invalidateQueries({ queryKey: ["amazon-items"] });
    },
    onError: (e: any) => setError(uploadErrorMessage(e, "Import failed")),
  });

  const busy = previewMut.isPending || confirmMut.isPending;

  function onFile(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file || memberId === null) return;
    setResult(null);
    previewMut.mutate({ file, memberId });
  }

  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-gray-200 dark:border-gray-700">
        <button type="button" onClick={() => setHelpChoice(!helpOpen)} aria-expanded={helpOpen}
          className="flex w-full items-center gap-2 px-3 py-2 text-sm font-medium text-gray-700 dark:text-gray-300">
          {helpOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          How to get your Amazon order history
        </button>
        {helpOpen && (
          <div className="px-3 pb-3 text-sm text-gray-600 dark:text-gray-300 space-y-2">
            <ol className="list-decimal pl-5 space-y-1">
              <li>Sign in to <strong>your own</strong> Amazon account and open Account &amp; Lists → <strong>Request Your Data</strong>.</li>
              <li>Choose <strong>Your Orders</strong>, submit, and confirm the email Amazon sends.</li>
              <li>When Amazon emails that your data is ready (usually a few hours to a few days), download the ZIP.</li>
              <li>Come back here, pick whose account it is, and upload the ZIP (or the Retail.OrderHistory CSV inside it).</li>
              <li>Repeat for each person. Re-import every month or two — orders already imported are skipped.</li>
            </ol>
            <p className="text-xs text-gray-500 dark:text-gray-400">
              The file is read on this computer only. Addresses, gift messages and tracking numbers are not saved.
            </p>
          </div>
        )}
      </div>

      <div>
        <label className="label" htmlFor="amazon-member">Whose account</label>
        <div className="flex flex-wrap items-center gap-2">
          <select id="amazon-member" className="input w-full max-w-sm" value={memberId ?? ""}
            disabled={busy}
            onChange={e => { setMemberChoice(parseInt(e.target.value)); setScopeChoice(null); resetFile(); }}>
            {members.length === 0 && <option value="">Add a person first…</option>}
            {members.map((m: any) => <option key={m.id} value={m.id}>{m.name}</option>)}
          </select>
          {!adding && (
            <button type="button" className="btn-secondary text-xs" onClick={() => setAdding(true)}>+ Add person</button>
          )}
        </div>
        {adding && (
          <form className="mt-2 flex gap-2" onSubmit={e => { e.preventDefault(); if (newName.trim()) addPersonMut.mutate(newName.trim()); }}>
            <input className="input w-full max-w-xs" placeholder="Name" aria-label="New person's name"
              value={newName} onChange={e => setNewName(e.target.value)} maxLength={100} />
            <button type="submit" className="btn-primary text-xs" disabled={!newName.trim() || addPersonMut.isPending}>Add</button>
            <button type="button" className="btn-secondary text-xs" onClick={() => { setAdding(false); setNewName(""); }}>Cancel</button>
          </form>
        )}
      </div>

      <div>
        <label className="label" htmlFor="amazon-scope">Orders to import</label>
        <select id="amazon-scope" className="input w-full max-w-sm" value={scope}
          onChange={e => setScopeChoice(e.target.value as "new" | "all")}>
          {lastDate && <option value="new">Only new since last import</option>}
          <option value="all">Everything</option>
        </select>
      </div>

      <label htmlFor="amazon-file-input"
        className={`block border-2 border-dashed border-gray-300 dark:border-gray-600 rounded-xl p-8 text-center transition-colors ${memberId === null ? "opacity-50" : "cursor-pointer hover:border-indigo-400 hover:bg-indigo-50/40 dark:hover:bg-indigo-900/10"}`}>
        <Upload size={32} className="mx-auto text-gray-400 mb-3" />
        <p className="text-sm font-medium text-gray-700 dark:text-gray-300">Click to choose your Amazon ZIP (usually “Your Orders.zip”)</p>
        <p className="text-xs text-gray-400 mt-1">Upload the whole ZIP, or the Retail.OrderHistory CSV from inside it</p>
        <input id="amazon-file-input" ref={fileRef} type="file" accept=".zip,.csv" className="hidden"
          disabled={memberId === null || lastPending || busy} onChange={onFile} />
      </label>

      {previewMut.isPending && <p className="text-sm text-gray-500 text-center">Reading file…</p>}

      {error && (
        <div role="alert" className="flex items-center gap-2 text-red-600 text-sm bg-red-50 dark:bg-red-900/20 rounded-lg px-3 py-2">
          <AlertCircle size={16} className="shrink-0" />
          {error}
        </div>
      )}

      {preview && (
        <div className="rounded-lg border border-gray-200 dark:border-gray-700 p-3 space-y-3">
          <p className="text-sm text-gray-700 dark:text-gray-300">{previewSentence(preview.stats, hidden)}</p>
          <div className="flex gap-2">
            <button type="button" className="btn-primary" disabled={confirmMut.isPending || preview.stats.items === 0}
              onClick={() => confirmMut.mutate(preview)}>
              {confirmMut.isPending ? "Importing…" : "Import"}
            </button>
            <button type="button" className="btn-secondary" onClick={resetFile}>Cancel</button>
          </div>
        </div>
      )}

      {result && (
        <div className="flex items-center gap-3 rounded-lg border border-green-200 bg-green-50 dark:bg-green-900/20 dark:border-green-800 px-3 py-2">
          <CheckCircle size={20} className="text-green-600 shrink-0" />
          <p className="text-sm text-green-800 dark:text-green-300">
            Imported {result.rows_added} items. Matched {result.matched_shipments} shipments to card charges; {result.unmatched_shipments} not matched yet.
          </p>
        </div>
      )}
    </div>
  );
}
