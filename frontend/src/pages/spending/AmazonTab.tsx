import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { ChevronDown, ChevronRight, X } from "lucide-react";
import { amazonApi, categoriesApi } from "../../api";
import { invalidateAmazonQueries } from "../../lib/amazonImport";
import AmazonUntypedReview from "./AmazonUntypedReview";
import { fmt, fmtDate } from "../../lib/utils";
import { maskMoneyText } from "../../lib/maskMoney";
import { flattenCategories, sortCategoryList } from "../../lib/selectOptions";
import { categoryLabel, selectedMonth, stackRows, tooltipEntries, monthFigures, AMAZON_PALETTE, type AmazonSummary } from "../../lib/amazonSummary";
import { useBalancesHidden } from "../../store/balanceVisibility";

interface Props {
  start: string;
  end: string;
  ct: { grid: string; tick: string; tooltip: string; tooltipBorder: string; tooltipText: string };
}

export default function AmazonTab({ start, end, ct }: Props) {
  const qc = useQueryClient();
  const hidden = useBalancesHidden();
  const money = (v: string | number) => maskMoneyText(hidden, fmt(v));

  const [mode, setMode] = useState<"member" | "type">("member");
  // The chart month picked, tied to the range it was picked in (see selectedMonth).
  const [picked, setPicked] = useState<{ month: string; range: string } | null>(null);
  const range = `${start}|${end}`;
  const [personFilter, setPersonFilter] = useState("");
  const [typeFilter, setTypeFilter] = useState("");
  const [showUnmatched, setShowUnmatched] = useState(false);
  const [keyword, setKeyword] = useState("");
  const [ruleCat, setRuleCat] = useState("");
  const [reviewing, setReviewing] = useState(false);

  const { data: summary, isLoading, isError } = useQuery<AmazonSummary>({
    queryKey: ["amazon-summary", start, end],
    queryFn: () => amazonApi.summary(start, end),
    enabled: !!start && !!end,
  });
  const { data: categories = [] } = useQuery<any[]>({ queryKey: ["categories"], queryFn: categoriesApi.list });
  // /categories returns a tree; children (Home, Health…) only exist nested, so flatten before any lookup.
  const flatCats = useMemo(() => flattenCategories(categories), [categories]);
  const catOptions = useMemo(() => sortCategoryList(flatCats, categories), [flatCats, categories]);
  const { data: rules = [] } = useQuery<any[]>({ queryKey: ["amazon-rules"], queryFn: amazonApi.rules });
  const { rows, keys } = useMemo(
    () => (summary ? stackRows(summary, mode) : { rows: [], keys: [] }),
    [summary, mode],
  );
  const month = selectedMonth(picked, range, rows);
  const setMonth = (m: string | null) => setPicked(m ? { month: m, range } : null);

  const { data: items = [], isError: itemsError } = useQuery<any[]>({
    queryKey: ["amazon-items", month, personFilter, typeFilter],
    queryFn: () =>
      amazonApi.items({
        month: month!,
        ...(personFilter ? { member_id: Number(personFilter) } : {}),
        ...(typeFilter ? { category_id: Number(typeFilter) } : {}),
      }),
    enabled: !!month,
  });

  // Count for the button and coverage card (no month filter, all people).
  const { data: untypedCount } = useQuery<{ count: number }>({ queryKey: ["amazon-untyped-count"], queryFn: amazonApi.untypedCount });
  const untypedN = untypedCount?.count ?? 0;
  const refresh = () => { invalidateAmazonQueries(qc); };
  const setType = useMutation({
    mutationFn: (v: { id: number; categoryId: number | null }) => amazonApi.setItemType(v.id, v.categoryId, true),
    onSuccess: () => { refresh(); },
  });
  const [applyFor, setApplyFor] = useState<{ ruleId: number; untyped: number; typed: number } | null>(null);
  const [alsoTyped, setAlsoTyped] = useState(false);
  const [applyError, setApplyError] = useState(false);
  const openApply = async (ruleId: number) => {
    setApplyError(false);
    try {
      const p = await amazonApi.previewRule(ruleId);
      setAlsoTyped(false);
      setApplyFor({ ruleId, untyped: p.untyped_matches, typed: p.typed_matches });
    } catch {
      setApplyFor(null);
      setApplyError(true);
    }
  };
  const addRule = useMutation({
    mutationFn: () => amazonApi.addRule({ keyword: keyword.trim(), category_id: Number(ruleCat) }),
    onSuccess: (rule: any) => {
      setKeyword(""); setRuleCat("");
      invalidateAmazonQueries(qc);
      openApply(rule.id);
    },
  });
  const applyRule = useMutation({
    mutationFn: (v: { ruleId: number; includeTyped: boolean }) => amazonApi.applyRule(v.ruleId, v.includeTyped),
    onSuccess: () => { setApplyFor(null); refresh(); },
  });
  const removeRule = useMutation({
    mutationFn: (id: number) => amazonApi.removeRule(id),
    onSuccess: () => { invalidateAmazonQueries(qc); },
  });

  const catName = (id: number) => categoryLabel(flatCats, id);

  if (isLoading) return <div className="card text-center py-8 text-gray-400 text-sm">Loading…</div>;
  if (isError) {
    return <div className="card text-center py-8 text-sm text-red-600" role="alert">Couldn't load Amazon data.</div>;
  }
  if (!summary || (summary.members.length === 0 && summary.months.length === 0)) {
    return (
      <div className="card text-center py-8 text-sm text-gray-500 dark:text-gray-400">
        No Amazon orders imported yet.{" "}
        <Link to="/import" className="text-indigo-600 dark:text-indigo-300 underline">Import → Amazon</Link>
      </div>
    );
  }
  const cov = summary.coverage;

  return (
    <div className="space-y-4">
      <div className="flex gap-1" role="group" aria-label="Group bars by">
        {([["member", "By person"], ["type", "By item type"]] as const).map(([m, label]) => (
          <button key={m} type="button" onClick={() => setMode(m)} aria-pressed={mode === m}
            className={`px-3 py-1 max-lg:min-h-[44px] text-xs rounded-md ${mode === m ? "bg-indigo-600 text-white" : "bg-gray-100 dark:bg-gray-700 text-gray-600 dark:text-gray-300"}`}>
            {label}
          </button>
        ))}
      </div>

      <div className="card">
        <p className="text-xs text-gray-500 dark:text-gray-400 mb-2">Click a month to see its items. Refunds are netted into each month.</p>
        <ResponsiveContainer width="100%" height={260}>
          <BarChart data={rows} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}
            onClick={(s: any) => { const m = s?.activeLabel; if (m) setMonth(month === m ? null : m); }}>
            <CartesianGrid strokeDasharray="3 3" stroke={ct.grid} />
            <XAxis dataKey="month" tick={{ fontSize: 10, fill: ct.tick }} axisLine={{ stroke: ct.grid }} tickLine={false} />
            <YAxis tickFormatter={(v: number) => (hidden ? "" : `$${Math.round(v)}`)} tick={{ fontSize: 11, fill: ct.tick }} axisLine={false} tickLine={false} />
            <Tooltip
              cursor={{ fill: ct.grid, fillOpacity: 0.35 }}
              wrapperStyle={{ zIndex: 20 }}
              allowEscapeViewBox={{ x: false, y: false }}
              content={({ active, payload, label }: any) => {
                if (!active) return null;
                const entries = tooltipEntries(payload);
                if (entries.length === 0) return null;
                const fig = monthFigures(summary, label);
                return (
                  <div className="rounded-md px-3 py-2 text-xs shadow-md"
                    style={{ background: ct.tooltip, border: `1px solid ${ct.tooltipBorder}`, color: ct.tooltipText }}>
                    <p className="font-medium mb-1">{label}</p>
                    {entries.map((e) => (
                      <p key={e.name} className="flex items-center gap-2">
                        <span className="inline-block w-2.5 h-2.5 rounded-sm shrink-0" style={{ background: e.color }} />
                        <span className="mr-auto">{e.name}</span>
                        <span className="tabular-nums">{money(e.value)}</span>
                      </p>
                    ))}
                    {fig && (
                      <p className="flex justify-between gap-4 mt-1 pt-1 border-t font-medium" style={{ borderColor: ct.tooltipBorder }}>
                        <span>Total</span><span className="tabular-nums">{money(fig.total)}</span>
                      </p>
                    )}
                    {fig && Number(fig.wants) !== 0 && (
                      <p className="flex justify-between gap-4"><span>Wants</span><span className="tabular-nums">{money(fig.wants)}</span></p>
                    )}
                  </div>
                );
              }} />
            <Legend wrapperStyle={{ zIndex: 1 }} formatter={(v) => <span style={{ color: ct.tick }} className="text-sm">{v}</span>} />
            {keys.map((k) => (
              <Bar key={k.key} dataKey={k.key} name={k.label} stackId="a" fill={k.color} cursor="pointer" />
            ))}
          </BarChart>
        </ResponsiveContainer>
      </div>

      {summary.wants_total != null && (
      <div className="card">
        <p className="text-sm font-medium">Could have saved by skipping Wants</p>
        <p className="text-2xl font-bold tabular-nums">{money(summary.wants_total)} <span className="text-sm font-normal text-gray-500 dark:text-gray-400">this period</span></p>
        <p className="text-xs text-gray-500 dark:text-gray-400">
          {summary.wants_monthly_average != null ? `${money(summary.wants_monthly_average)} / mo average` : "No full month yet"}
        </p>
      </div>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        {summary.members.map((m, i) => (
          <div key={m.member_id} className="card">
            <p className="text-sm font-medium flex items-center gap-2">
              <span className="inline-block w-2.5 h-2.5 rounded-full" style={{ background: AMAZON_PALETTE[i % AMAZON_PALETTE.length] }} />
              {m.name}
            </p>
            <p className="text-2xl font-bold tabular-nums">{money(m.total)}</p>
            <p className="text-xs text-gray-500 dark:text-gray-400">
              {m.monthly_average != null ? `${money(m.monthly_average)} avg / mo` : "No full month yet"}
            </p>
            <p className="text-xs text-gray-500 dark:text-gray-400">
              {m.last_import_date ? `Last import: ${fmtDate(m.last_import_date)}` : (
                <>No import yet — see <Link to="/import" className="underline">Import → Amazon</Link></>
              )}
            </p>
          </div>
        ))}
      </div>

      <div className="card text-sm">
        <p>
          {maskMoneyText(hidden, `Imported orders explain ${fmt(cov.explained_total)} of ${fmt(cov.amazon_charges_total)} in Amazon charges (${cov.percent}%).`)}
        </p>
        <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
          <span className="text-gray-500 dark:text-gray-400">
            {untypedN === 0 ? "Every item has a type." : `${untypedN} item${untypedN === 1 ? "" : "s"} still untyped.`}
          </span>
          {untypedN > 0 && (
            <button type="button" className="text-indigo-600 dark:text-indigo-300 underline max-lg:min-h-[44px]" onClick={() => setReviewing(true)}>
              Untyped ({untypedN})
            </button>
          )}
        </div>
        {cov.unmatched.length > 0 && (
          <>
            <button type="button" className="mt-2 flex items-center gap-1 text-xs text-indigo-600 dark:text-indigo-300 max-lg:min-h-[44px]"
              onClick={() => setShowUnmatched((v) => !v)} aria-expanded={showUnmatched}>
              {showUnmatched ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
              {cov.unmatched.length} unmatched charge{cov.unmatched.length === 1 ? "" : "s"}
            </button>
            {showUnmatched && (
              <ul className="mt-2 divide-y divide-gray-100 dark:divide-gray-700">
                {cov.unmatched.map((u) => (
                  <li key={`${u.kind}-${u.id}`} className="flex justify-between gap-3 py-1 text-xs">
                    <span className="min-w-0 truncate">{fmtDate(u.date)} · {u.description}</span>
                    <span className="tabular-nums shrink-0">{money(u.amount)}</span>
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </div>

      {reviewing && (
        <AmazonUntypedReview members={summary.members} catOptions={catOptions} flatCats={flatCats} money={money}
          onClose={() => setReviewing(false)} />
      )}

      {month && (
        <div className="card">
          <div className="flex flex-wrap items-center gap-2 mb-3">
            <h3 className="font-semibold text-sm mr-auto">
              Items in {month}
              {(() => { const f = monthFigures(summary, month); return f && Number(f.wants) !== 0 ? <span className="font-normal text-xs text-gray-500 dark:text-gray-400"> · Wants: {money(f.wants)}</span> : null; })()}
            </h3>
            <select className="input w-auto" aria-label="Filter by person" value={personFilter} onChange={(e) => setPersonFilter(e.target.value)}>
              <option value="">All people</option>
              {summary.members.map((m) => <option key={m.member_id} value={m.member_id}>{m.name}</option>)}
            </select>
            <select className="input w-auto" aria-label="Filter by item type" value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)}>
              <option value="">All item types</option>
              {catOptions.map((c) => <option key={c.id} value={c.id}>{categoryLabel(flatCats, c.id)}</option>)}
            </select>
            <button type="button" aria-label="Close item list" onClick={() => setMonth(null)} className="p-1 max-lg:min-h-[44px]"><X size={16} /></button>
          </div>
          {itemsError ? (
            <p className="text-sm text-red-600" role="alert">Couldn't load Amazon data.</p>
          ) : items.length === 0 ? (
            <p className="text-sm text-gray-400">No items match.</p>
          ) : (
            <ul className="divide-y divide-gray-100 dark:divide-gray-700">
              {items.map((it) => (
                <li key={it.id} className="py-2 flex flex-wrap items-center gap-2 text-sm">
                  <div className="min-w-0 flex-1 basis-48">
                    <p className="truncate">{it.product_name}{it.quantity > 1 ? ` ×${it.quantity}` : ""}</p>
                    <p className="text-xs text-gray-500 dark:text-gray-400">{it.member_name} · {fmtDate(it.order_date)}{it.shipped_elsewhere && <span className="ml-1 px-1.5 rounded bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-200" title="Shipped to an address other than your usual one">gift?</span>}</p>
                  </div>
                  <select className="input w-auto max-w-[11rem]" aria-label={`Item type for ${it.product_name}`}
                    value={it.category_id ?? ""} disabled={setType.isPending}
                    onChange={(e) => setType.mutate({ id: it.id, categoryId: e.target.value ? Number(e.target.value) : null })}>
                    <option value="">Untyped</option>
                    {catOptions.map((c) => <option key={c.id} value={c.id}>{categoryLabel(flatCats, c.id)}</option>)}
                  </select>
                  <span className="tabular-nums font-medium w-20 text-right">{money(it.item_total)}</span>
                </li>
              ))}
            </ul>
          )}
          {setType.isError && <p className="text-xs text-red-600 mt-2" role="alert">Could not change the item type.</p>}
        </div>
      )}

      <div className="card">
        <h3 className="font-semibold text-sm mb-2">Item type rules</h3>
        <p className="text-xs text-gray-500 dark:text-gray-400 mb-2">Changing an item's type remembers it for that product: its other purchases, and future imports of it, get the same type.</p>
        {rules.length === 0 ? (
          <p className="text-sm text-gray-400 mb-2">No rules yet.</p>
        ) : (
          <ul className="divide-y divide-gray-100 dark:divide-gray-700 mb-3">
            {rules.map((r) => (
              <li key={r.id} className="flex items-center gap-2 py-1 text-sm">
                <span className="min-w-0 flex-1 truncate">“{r.keyword}” → {catName(r.category_id)}</span>
                <button type="button" className="text-xs text-indigo-600 dark:text-indigo-300 px-1 max-lg:min-h-[44px]" onClick={() => openApply(r.id)}>Apply</button>
                <button type="button" aria-label={`Remove rule ${r.keyword}`} className="p-1 max-lg:min-h-[44px]" onClick={() => removeRule.mutate(r.id)}><X size={14} /></button>
              </li>
            ))}
          </ul>
        )}
        <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); if (keyword.trim() && ruleCat) addRule.mutate(); }}>
          <input className="input w-auto flex-1 basis-40" placeholder="Keyword" aria-label="Rule keyword" maxLength={64} value={keyword} onChange={(e) => setKeyword(e.target.value)} />
          <select className="input w-auto" aria-label="Rule item type" value={ruleCat} onChange={(e) => setRuleCat(e.target.value)}>
            <option value="">Item type…</option>
            {catOptions.map((c) => <option key={c.id} value={c.id}>{categoryLabel(flatCats, c.id)}</option>)}
          </select>
          <button type="submit" className="btn-primary max-lg:min-h-[44px]" disabled={!keyword.trim() || !ruleCat || addRule.isPending}>Add rule</button>
        </form>
        {applyError && <p className="text-xs text-red-600 mt-2" role="alert">Couldn't check which items match that rule.</p>}
        {applyFor && (() => {
          const rule = rules.find((r) => r.id === applyFor.ruleId);
          return (
            <div className="mt-3 rounded-md bg-indigo-50 dark:bg-indigo-900/30 p-3 text-sm" role="status">
              <p>
                {applyFor.untyped} untyped item{applyFor.untyped === 1 ? "" : "s"} match
                {rule ? ` “${rule.keyword}”` : ""}.
              </p>
              {applyFor.typed > 0 && (
                <label className="flex items-center gap-2 mt-1 text-xs">
                  <input type="checkbox" checked={alsoTyped} onChange={(e) => setAlsoTyped(e.target.checked)} />
                  also re-type {applyFor.typed} already typed
                </label>
              )}
              <div className="flex gap-2 mt-2">
                <button type="button" className="btn-primary max-lg:min-h-[44px]"
                  disabled={applyRule.isPending || (applyFor.untyped === 0 && !(alsoTyped && applyFor.typed > 0))}
                  onClick={() => applyRule.mutate({ ruleId: applyFor.ruleId, includeTyped: alsoTyped })}>Apply</button>
                <button type="button" className="text-xs max-lg:min-h-[44px]" onClick={() => setApplyFor(null)}>Dismiss</button>
              </div>
              {applyRule.isError && <p className="text-xs text-red-600 mt-1" role="alert">Could not apply the rule.</p>}
            </div>
          );
        })()}
        {addRule.isError && <p className="text-xs text-red-600 mt-2" role="alert">Could not add the rule.</p>}
      </div>
    </div>
  );
}
