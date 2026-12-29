import React, { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { LayoutList, Square, X } from "lucide-react";
import { amazonApi } from "../../api";
import { fmtDate } from "../../lib/utils";
import { invalidateAmazonQueries } from "../../lib/amazonImport";
import { categoryLabel, currentReviewItem, reviewKeyAction, reviewPosition } from "../../lib/amazonSummary";

type Sort = "amount" | "date" | "name";

interface Props {
  members: { member_id: number; name: string }[];
  catOptions: any[];
  flatCats: any[];
  money: (v: string | number) => string;
  onClose: () => void;
}

/** Review every untyped Amazon item: one card at a time, or a compact list. Context only. */
export default function AmazonUntypedReview({ members, catOptions, flatCats, money, onClose }: Props) {
  const qc = useQueryClient();
  const [sort, setSort] = useState<Sort>("amount");
  const [person, setPerson] = useState("");
  const [view, setView] = useState<"card" | "list">("card");
  const [skipped, setSkipped] = useState<Set<number>>(new Set());
  const [total, setTotal] = useState<number | null>(null);
  const [cat, setCat] = useState("");

  const { data: items = [], isError, isFetching } = useQuery<any[]>({
    queryKey: ["amazon-untyped", sort, person],
    queryFn: () => amazonApi.untyped({ sort, ...(person ? { member_id: Number(person) } : {}) }),
  });

  // A new sort/person starts a fresh pass.
  useEffect(() => { setSkipped(new Set()); setTotal(null); }, [sort, person]);
  useEffect(() => { if (total === null && !isFetching) setTotal(items.length); }, [total, isFetching, items.length]);

  const save = useMutation({
    mutationFn: (v: { id: number; categoryId: number }) => amazonApi.setItemType(v.id, v.categoryId, true),
    onSuccess: () => {
      setCat("");
      invalidateAmazonQueries(qc);
    },
  });

  const current = currentReviewItem(items, skipped);
  const saveNext = () => { if (current && cat && !save.isPending) save.mutate({ id: current.id, categoryId: Number(cat) }); };
  const skip = () => { if (current) { setSkipped((s) => new Set(s).add(current.id)); setCat(""); } };

  // Scoped to the card: keys pressed elsewhere on the page (other inputs, selects) never reach it.
  const onCardKey = (e: React.KeyboardEvent<HTMLDivElement>) => {
    const t = e.target as HTMLElement;
    const act = reviewKeyAction({ key: e.key, tag: t.tagName, editable: t.isContentEditable });
    if (act === "save") { e.preventDefault(); saveNext(); }
    else if (act === "skip") { e.preventDefault(); skip(); }
  };

  const catSelect = (value: string, onChange: (v: string) => void, label: string) => (
    <select className="input w-auto max-w-[14rem]" aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">Choose a type…</option>
      {catOptions.map((c) => <option key={c.id} value={c.id}>{categoryLabel(flatCats, c.id)}</option>)}
    </select>
  );

  return (
    <div className="card">
      <div className="flex flex-wrap items-center gap-2 mb-3">
        <h3 className="font-semibold text-sm mr-auto">Untyped items ({items.length})</h3>
        <select className="input w-auto" aria-label="Sort untyped items" value={sort} onChange={(e) => setSort(e.target.value as Sort)}>
          <option value="amount">Largest first</option>
          <option value="date">Newest</option>
          <option value="name">A–Z</option>
        </select>
        <select className="input w-auto" aria-label="Filter untyped by person" value={person} onChange={(e) => setPerson(e.target.value)}>
          <option value="">All people</option>
          {members.map((m) => <option key={m.member_id} value={m.member_id}>{m.name}</option>)}
        </select>
        <button type="button" className="p-1 max-lg:min-h-[44px]" aria-pressed={view === "list"}
          aria-label={view === "list" ? "Show one at a time" : "Show compact list"}
          onClick={() => setView(view === "list" ? "card" : "list")}>
          {view === "list" ? <Square size={16} /> : <LayoutList size={16} />}
        </button>
        <button type="button" aria-label="Close untyped review" onClick={onClose} className="p-1 max-lg:min-h-[44px]"><X size={16} /></button>
      </div>

      {isError ? (
        <p className="text-sm text-red-600" role="alert">Couldn't load untyped items.</p>
      ) : items.length === 0 ? (
        <p className="text-sm text-gray-400">Nothing left to type.</p>
      ) : view === "list" ? (
        <ul className="divide-y divide-gray-100 dark:divide-gray-700">
          {items.map((it) => (
            <li key={it.id} className="py-2 flex flex-wrap items-center gap-2 text-sm">
              <div className="min-w-0 flex-1 basis-48">
                <p className="truncate">{it.product_name}{it.quantity > 1 ? ` ×${it.quantity}` : ""}</p>
                <p className="text-xs text-gray-500 dark:text-gray-400">{it.member_name} · {fmtDate(it.order_date)}{it.shipped_elsewhere && <span className="ml-1 px-1.5 rounded bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-200" title="Shipped to an address other than your usual one">gift?</span>}</p>
              </div>
              <select className="input w-auto max-w-[11rem]" aria-label={`Item type for ${it.product_name}`} value="" disabled={save.isPending}
                onChange={(e) => e.target.value && save.mutate({ id: it.id, categoryId: Number(e.target.value) })}>
                <option value="">Untyped</option>
                {catOptions.map((c) => <option key={c.id} value={c.id}>{categoryLabel(flatCats, c.id)}</option>)}
              </select>
              <span className="tabular-nums font-medium w-20 text-right">{money(it.item_total)}</span>
            </li>
          ))}
        </ul>
      ) : !current ? (
        <div className="text-sm">
          <p className="text-gray-500 dark:text-gray-400 mb-2">You've skipped the rest ({items.length}).</p>
          <button type="button" className="btn-primary max-lg:min-h-[44px]" onClick={() => setSkipped(new Set())}>Review skipped again</button>
        </div>
      ) : (
        <div tabIndex={0} onKeyDown={onCardKey} aria-label="Untyped item review card" className="outline-none focus-visible:ring-2 focus-visible:ring-indigo-400 rounded-md">
          <p className="text-xs text-gray-500 dark:text-gray-400 mb-2">
            {reviewPosition(total ?? items.length, items.length, skipped.size)} of {total ?? items.length}
          </p>
          <p className="font-medium">{current.product_name}{current.quantity > 1 ? ` ×${current.quantity}` : ""}</p>
          <p className="text-xs text-gray-500 dark:text-gray-400 mb-1">
            {current.member_name} · {fmtDate(current.order_date)}{current.department ? ` · ${current.department}` : ""}{current.shipped_elsewhere && <span className="ml-1 px-1.5 rounded bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-200" title="Shipped to an address other than your usual one">gift?</span>}
          </p>
          <p className="text-2xl font-bold tabular-nums mb-3">{money(current.item_total)}</p>
          <div className="flex flex-wrap items-center gap-2">
            {catSelect(cat, setCat, "Item type for this product")}
            <button type="button" className="btn-primary max-lg:min-h-[44px]" disabled={!cat || save.isPending} onClick={saveNext}>Save &amp; next</button>
            <button type="button" className="px-3 py-1 text-sm rounded-md bg-gray-100 dark:bg-gray-700 max-lg:min-h-[44px]" onClick={skip}>Skip</button>
          </div>
          <p className="text-xs text-gray-500 dark:text-gray-400 mt-2">Enter saves and moves on, → skips. Saving remembers the type for this product.</p>
        </div>
      )}
      {save.isError && <p className="text-xs text-red-600 mt-2" role="alert">Could not change the item type.</p>}
    </div>
  );
}
