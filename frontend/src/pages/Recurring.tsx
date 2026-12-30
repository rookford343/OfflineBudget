import { ALL_MONTHS, MONTH_SHORT, activeMonthsLabel, activeMonthsPayload, hasNoMonthsSelected } from "../lib/activeMonths";
import { useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { recurringApi, accountsApi, categoriesApi, cardsApi, billOverridesApi, householdMembersApi } from "../api";
import { fmt, fmtDate } from "../lib/utils";
import { ChevronDown, ChevronRight, Plus, Pencil, Trash2, TrendingDown, X, Sparkles, HelpCircle, CreditCard, Receipt, CalendarClock } from "lucide-react";
import HelpPanel from "../components/HelpPanel";
import BillsToConfirm from "../components/BillsToConfirm";
import AmountDrift from "../components/AmountDrift";
import TriageInbox from "../components/TriageInbox";
import RecurringSummaryStrip from "../components/RecurringSummaryStrip";
import RecurringGroupPicker from "../components/RecurringGroupPicker";
import { maskIfHidden, useBalancesHidden } from "../store/balanceVisibility";
import { splitGrouped } from "../lib/recurringGroups";
import RecurringCategoryRollup from "../components/RecurringCategoryRollup";
import RecurringOwnerRollup from "../components/RecurringOwnerRollup";
import RecurringAccountRollup from "../components/RecurringAccountRollup";
import { CategoryOptions, AccountOptions, RecurringOptions } from "../lib/selectOptions";
import { sortCategoryList, byName } from "../lib/selectOptions";
import { canOverrideBill, nextMonthlyDue } from "../lib/billOverride";

const MONTHS = ["January","February","March","April","May","June","July","August","September","October","November","December"];

/** "Jun 2027" from an ISO date, for end-date labels. Parsed at noon so a
 *  UTC-negative timezone can't shift the date back a day. */
function endMonthLabel(iso: string): string {
  const d = new Date(iso + "T12:00:00");
  return `${MONTHS[d.getMonth()].slice(0, 3)} ${d.getFullYear()}`;
}

const emptyForm = { name: "", amount: "", type: "expense", frequency: "monthly", month_of_year: "1", account_id: "", category_id: "", owner_id: "", card_id: "", day_of_month: "15", start_date: new Date().toISOString().slice(0, 10), end_date: "", notes: "", active_months: ALL_MONTHS as number[], statement_day: "", amount_varies: false, is_floating: false, is_essential: true, pending_amount: "", pending_amount_effective_date: "" };

export default function Recurring() {
  // Linking a detected descriptor to an item that already tracks that bill,
  // instead of adding a near-duplicate under the raw bank string.
  const [linkFor, setLinkFor] = useState<string | null>(null);
  const [linkItemId, setLinkItemId] = useState("");
  const [linkResult, setLinkResult] = useState<string | null>(null);
  const [billEditId, setBillEditId] = useState<number | null>(null);
  const [billAmt, setBillAmt] = useState("");
  const qc = useQueryClient();

  // The month the summary strip and the floating-item status display both
  // read -- lifted up from RecurringSummaryStrip (its only caller) so the
  // two stay in lockstep instead of showing two different "which month"
  // notions on the same page.
  const now = new Date();
  const [year, setYear] = useState(now.getFullYear());
  const [month, setMonth] = useState(now.getMonth() + 1);
  function shiftMonth(delta: number) {
    let m = month + delta;
    let y = year;
    if (m > 12) { m = 1; y += 1; }
    if (m < 1) { m = 12; y -= 1; }
    setMonth(m);
    setYear(y);
  }

  // Per-item Matched/Pending/Skipped read for floating items, scoped to the
  // same month as the summary strip above.
  const { data: floatingStatus = [] } = useQuery<any[]>({
    queryKey: ["recurring-floating-status", year, month],
    queryFn: () => recurringApi.floatingStatus(year, month),
  });
  const floatingStatusByItemId: Record<number, any> = Object.fromEntries(
    floatingStatus.map((s: any) => [s.recurring_item_id, s]),
  );
  const invalidateFloatingStatus = () => {
    qc.invalidateQueries({ queryKey: ["recurring-floating-status"] });
    // Skip/unskip changes month_base's output for this month, which the
    // summary strip's totals (recurring-month-summary) and the category
    // rollup (recurring-breakdown) both read -- without this they kept
    // showing stale totals right after a skip/unskip, same keys the
    // item-edit mutation's done() below already invalidates for an
    // equivalent amount-affecting change.
    qc.invalidateQueries({ queryKey: ["recurring-month-summary"] });
    qc.invalidateQueries({ queryKey: ["recurring-breakdown"] });
  };
  const skipMut = useMutation({
    mutationFn: ({ itemId, year: y, month: m }: { itemId: number; year: number; month: number }) =>
      recurringApi.skipMonth(itemId, y, m),
    onSuccess: invalidateFloatingStatus,
  });
  const unskipMut = useMutation({
    mutationFn: ({ itemId, year: y, month: m }: { itemId: number; year: number; month: number }) =>
      recurringApi.unskipMonth(itemId, y, m),
    onSuccess: invalidateFloatingStatus,
  });

  // Known statement amounts for upcoming occurrences. Keyed by
  // "<itemId>|<dueDate>" so a row can find its own without scanning.
  const { data: overrides = [] } = useQuery<any[]>({
    queryKey: ["bill-overrides"],
    queryFn: () => billOverridesApi.list(true),
  });
  const overrideByKey: Record<string, any> = {};
  overrides.forEach((o: any) => { overrideByKey[`${o.recurring_item_id}|${o.due_date}`] = o; });

  const invalidateBills = () => {
    qc.invalidateQueries({ queryKey: ["bill-overrides"] });
    // The forecast reads these, so a stale projection would otherwise sit on
    // screen showing the estimate that was just replaced. Was invalidating a
    // "forecast" key that matches nothing -- every real forecast query key is
    // "forecast-quarters"/"forecast-multi-year"/"forecast-risk" (a distinct
    // string, not a shared array prefix with "forecast"), same dead-key bug
    // found in Forecast.tsx's settleMut on 2026-08-24.
    qc.invalidateQueries({ queryKey: ["forecast-quarters"] });
    qc.invalidateQueries({ queryKey: ["forecast-multi-year"] });
    qc.invalidateQueries({ queryKey: ["forecast-risk"] });
    qc.invalidateQueries({ queryKey: ["budget-snapshot"] });
    // Same reasoning as the two invalidations below: an override changes the
    // real amount for its one occurrence, which the summary strip's month
    // totals read directly.
    qc.invalidateQueries({ queryKey: ["recurring-month-summary"] });
    // The Dashboard's Upcoming Bills card reads actuals through this same
    // endpoint, so without this it would keep showing the old estimate
    // until something else happened to refetch it.
    qc.invalidateQueries({ queryKey: ["recurring-upcoming"] });
  };
  const linkMut = useMutation({
    mutationFn: ({ itemId, pattern }: { itemId: number; pattern: string }) =>
      recurringApi.linkPattern(itemId, { pattern }),
    onSuccess: (r: any) => {
      const bits = [];
      if (r.linked_checking) bits.push(`${r.linked_checking} checking`);
      if (r.linked_card) bits.push(`${r.linked_card} card`);
      setLinkResult(
        (bits.length ? `Filed ${bits.join(" + ")} transaction(s). ` : "No past transactions matched. ") +
        (r.rule_created ? `Future ones will classify as ${r.category_name} automatically.`
          : r.rule_id ? "A rule for this pattern already existed."
          : "Add a category to that item to auto-classify future ones."),
      );
      qc.invalidateQueries({ queryKey: ["recurring"] });
      qc.invalidateQueries({ queryKey: ["transactions"] });
      // Without this the row stayed on screen even once the backend had
      // stopped suggesting it -- the list was never refetched.
      qc.invalidateQueries({ queryKey: ["recurring-suggestions"] });
      setLinkFor(null); setLinkItemId("");
      // Confirmation, not a permanent banner: the row it referred to is gone
      // from the list, so leaving the text behind reads as unfinished work.
      window.setTimeout(() => setLinkResult(null), 6000);
    },
  });

  const setBillMut = useMutation({
    mutationFn: (data: object) => billOverridesApi.upsert(data),
    onSuccess: () => { invalidateBills(); setBillEditId(null); setBillAmt(""); },
  });
  const clearBillMut = useMutation({
    mutationFn: (id: number) => billOverridesApi.remove(id),
    onSuccess: invalidateBills,
  });
  const [showHelp, setShowHelp] = useState(false);
  const balancesHidden = useBalancesHidden();
  const [openGroups, setOpenGroups] = useState<Set<string>>(new Set());
  const toggleGroup = (key: string) =>
    setOpenGroups((s) => { const n = new Set(s); n.has(key) ? n.delete(key) : n.add(key); return n; });
  const { data: items = [] } = useQuery<any[]>({ queryKey: ["recurring"], queryFn: () => recurringApi.list(false) });
  const { data: breakdown } = useQuery<any>({ queryKey: ["recurring-breakdown"], queryFn: recurringApi.breakdown });
  const { data: accounts = [] } = useQuery({ queryKey: ["accounts"], queryFn: accountsApi.list });
  const { data: categories = [] } = useQuery({ queryKey: ["categories"], queryFn: categoriesApi.list });
  const { data: cards = [] } = useQuery<any[]>({ queryKey: ["cards"], queryFn: cardsApi.list });
  const { data: householdMembers = [] } = useQuery<any[]>({ queryKey: ["household-members"], queryFn: householdMembersApi.list });
  const activeCards = (cards as any[]).filter((c: any) => c.is_active);
  const allCats = sortCategoryList(categories.flatMap((c: any) => [c, ...(c.children ?? [])]), categories as any[]);

  const { data: suggestions = [] } = useQuery<any[]>({
    queryKey: ["recurring-suggestions"],
    queryFn: () => recurringApi.suggestions(),
    staleTime: 5 * 60 * 1000,
  });
  const [dismissedSuggestions, setDismissedSuggestions] = useState<Set<string>>(() => {
    try {
      const saved = sessionStorage.getItem("dismissedSuggestions");
      return saved ? new Set(JSON.parse(saved)) : new Set();
    } catch { return new Set(); }
  });

  const [showForm, setShowForm] = useState(false);
  const [editItem, setEditItem] = useState<any | null>(null);
  const [form, setForm] = useState({ ...emptyForm });
  const [deleteId, setDeleteId] = useState<number | null>(null);
  // Has the user manually touched the Essential checkbox in this form
  // session? Until they do, picking a category on a brand-new item
  // auto-defaults is_essential from that category's is_discretionary --
  // once true, that auto-default never fires again ("create-time default,
  // then manual forever").
  const [essentialTouched, setEssentialTouched] = useState(false);

  const createMut = useMutation({ mutationFn: recurringApi.create, onSuccess: done });
  const updateMut = useMutation({ mutationFn: ({ id, data }: any) => recurringApi.update(id, data), onSuccess: done });
  const deleteMut = useMutation({ mutationFn: recurringApi.remove, onSuccess: () => { qc.invalidateQueries({ queryKey: ["recurring"] }); qc.invalidateQueries({ queryKey: ["recurring-breakdown"] }); qc.invalidateQueries({ queryKey: ["recurring-month-summary"] }); qc.invalidateQueries({ queryKey: ["recurring-contingency"] }); setDeleteId(null); } });
  // "+ Add person" in the Owner select: creates the household member, then
  // selects it on the open form the same way a newly-added category or
  // account would be picked up -- the mutation's onSuccess writes straight
  // into `form.owner_id` rather than requiring a second selection step.
  const createOwnerMut = useMutation({
    mutationFn: (name: string) => householdMembersApi.create({ name }),
    onSuccess: (newMember: any) => {
      qc.invalidateQueries({ queryKey: ["household-members"] });
      setForm((f) => ({ ...f, owner_id: String(newMember.id) }));
    },
  });
  function handleOwnerChange(value: string) {
    if (value === "__add_person__") {
      const name = window.prompt("Household member's name:");
      if (name && name.trim()) createOwnerMut.mutate(name.trim());
      return;
    }
    setForm({ ...form, owner_id: value });
  }

  function done() { qc.invalidateQueries({ queryKey: ["recurring"] }); qc.invalidateQueries({ queryKey: ["amount-drift"] }); qc.invalidateQueries({ queryKey: ["recurring-breakdown"] }); qc.invalidateQueries({ queryKey: ["recurring-month-summary"] }); qc.invalidateQueries({ queryKey: ["recurring-contingency"] }); setShowForm(false); setEditItem(null); }
  function openNew() { setForm({ ...emptyForm, account_id: accounts[0]?.id?.toString() ?? "" }); setEditItem(null); setEssentialTouched(false); setShowForm(true); }
  function openEdit(i: any) { setEditItem(i); setForm({ name: i.name, amount: i.amount, type: i.type, frequency: i.frequency ?? "monthly", month_of_year: String(i.month_of_year ?? "1"), account_id: String(i.account_id), category_id: String(i.category_id ?? ""), owner_id: String(i.owner_id ?? ""), card_id: String(i.card_id ?? ""), day_of_month: String(i.day_of_month), start_date: i.start_date, end_date: i.end_date ?? "", notes: i.notes ?? "", active_months: (i.active_months ?? ALL_MONTHS) as number[], statement_day: i.statement_day != null ? String(i.statement_day) : "", amount_varies: !!i.amount_varies, is_floating: !!i.is_floating, is_essential: !!i.is_essential, pending_amount: i.pending_amount != null ? String(i.pending_amount) : "", pending_amount_effective_date: i.pending_amount_effective_date ?? "" }); setEssentialTouched(false); setShowForm(true); }

  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (hasNoMonthsSelected(form.active_months)) return;
    const data = { ...form, amount: parseFloat(form.amount), account_id: parseInt(form.account_id), category_id: form.category_id ? parseInt(form.category_id) : null, owner_id: form.owner_id ? parseInt(form.owner_id) : null, card_id: form.card_id ? parseInt(form.card_id) : null, day_of_month: parseInt(form.day_of_month), month_of_year: (form.frequency === "yearly" || form.frequency === "quarterly") ? parseInt(form.month_of_year) : null, active_months: activeMonthsPayload(form.active_months), end_date: form.end_date || null, statement_day: form.statement_day ? parseInt(form.statement_day) : null, is_floating: form.frequency === "monthly" && !!form.is_floating, is_essential: form.is_essential, pending_amount: form.pending_amount ? parseFloat(form.pending_amount) : null, pending_amount_effective_date: form.pending_amount_effective_date || null };
    if (editItem) updateMut.mutate({ id: editItem.id, data });
    else createMut.mutate(data);
  }

  const visibleSuggestions = suggestions.filter((s: any) => !dismissedSuggestions.has(s.description));

  const income = items.filter((i: any) => i.type === "income" && i.is_active);
  const checkingExpenses = items.filter((i: any) => i.type === "expense" && !i.card_id && i.is_active);
  const ccCharges = items.filter((i: any) => i.type === "expense" && i.card_id && i.is_active);
  const ccPayments = items.filter((i: any) => i.type === "credit_card_payment" && i.is_active);
  const inactive = items.filter((i: any) => !i.is_active);
  // Monthly-equivalent and end-date runway come from /recurring/breakdown,
  // which lists every item (active, ending and paused) for every frequency.
  const breakdownItems = [...(breakdown?.ongoing ?? []), ...(breakdown?.ending ?? []), ...(breakdown?.inactive ?? [])];
  const byId: Record<number, any> = Object.fromEntries(breakdownItems.map((i: any) => [i.id, i]));
  const perMonth = (i: any) => parseFloat(byId[i.id]?.monthly_equivalent ?? "0");

  function ItemRow({ item }: { item: any }) {
    const isYearly = item.frequency === "yearly";
    const isQuarterly = item.frequency === "quarterly";
    const isCcPayment = item.type === "credit_card_payment";
    const isCcCharge = item.type === "expense" && item.card_id;
    const cardName = (isCcPayment || isCcCharge) ? activeCards.find((c: any) => c.id === item.card_id)?.name : null;
    const dayNoun = item.day_of_month === 0 ? "last day" : item.day_of_month;
    const dayLabel = isYearly
      ? `${MONTHS[(item.month_of_year ?? 1) - 1]} ${dayNoun} each year`
      : isQuarterly
        ? `${MONTHS[(item.month_of_year ?? 1) - 1]} ${dayNoun}, then every 3 months`
        : `${item.day_of_month === 0 ? "Last day" : `Day ${item.day_of_month}`} each month`;
    // Monthly expenses get inline actual entry, card-paid ones included --
    // the utility-bill case, where the real statement differs from the
    // modelled amount every cycle.
    const canOverride = canOverrideBill(item);
    const dueDate = canOverride ? nextMonthlyDue(item.day_of_month, new Date(), item.active_months) : null;
    const override = dueDate ? overrideByKey[`${item.id}|${dueDate}`] : null;
    const projected = parseFloat(item.amount || "0");
    const actual = override ? parseFloat(override.actual_amount) : null;
    const variance = override ? parseFloat(override.variance ?? "0") : 0;

    // Matched/Pending/Skipped read for this (floating item, selected month),
    // scoped to floating items only per the design doc's status display --
    // a fixed-day item already shows its real state through the due-date
    // badge above and the actual-amount entry below.
    const fs = item.is_floating ? floatingStatusByItemId[item.id] : null;
    const floatingStatusValue: "matched" | "pending" | "skipped" = fs?.status ?? "pending";
    const floatingVariance = fs?.variance != null ? parseFloat(fs.variance) : 0;
    const skipBusy = skipMut.isPending || unskipMut.isPending;

    return (
      <div className="py-2.5 border-b border-gray-50 last:border-0">
      <div className="flex items-center justify-between max-lg:gap-2">
        <div className="max-lg:min-w-0">
          <p className="text-sm font-medium text-gray-900 dark:text-white">{item.name}</p>
          <div className="flex max-lg:flex-wrap items-center gap-1.5 mt-0.5">
            {isCcPayment
              ? <span className="badge-blue">CC payment</span>
              : <span className={isYearly || isQuarterly ? "badge-amber" : "badge-blue"}>{item.frequency}</span>
            }
            <span className="text-xs text-gray-400">{dayLabel}</span>
            {activeMonthsLabel(item.active_months) && (
              <span className="badge-amber" title="Runs only in these months">{activeMonthsLabel(item.active_months)}</span>
            )}
            {cardName && <span className="text-xs text-gray-400">· {cardName}</span>}
            {item.end_date && (
              <span className="badge-amber" title={`Ends ${item.end_date}`}>
                {(byId[item.id]?.months_remaining ?? 0) === 0
                  ? "ended"
                  : `ends ${endMonthLabel(item.end_date)} · ${byId[item.id]?.months_remaining} mo`}
              </span>
            )}
            {item.pending_amount != null && (
              <span className="badge-amber" title={`Changes to ${fmt(item.pending_amount)} on ${fmtDate(item.pending_amount_effective_date)}`}>
                → {fmt(item.pending_amount)} on {fmtDate(item.pending_amount_effective_date)}
              </span>
            )}
          </div>
        </div>
        <div className="flex items-center gap-3 max-lg:gap-1 max-lg:shrink-0">
          <div className="text-right">
            <span className={`text-sm font-bold tabular-nums ${item.type === "income" ? "text-green-600" : "text-red-600"}`}>
              {item.type === "income" ? "+" : "-"}{fmt(item.amount)}
            </span>
            {(isYearly || isQuarterly) && byId[item.id] && <p className="text-xs text-gray-400 tabular-nums">{fmt(perMonth(item))}/mo</p>}
          </div>
          {canOverride && (
            <button
              onClick={() => { setBillEditId(billEditId === item.id ? null : item.id); setBillAmt(actual !== null ? String(actual) : ""); }}
              className={`btn-ghost p-1 ${override ? "text-indigo-600" : ""}`}
              title="Enter the actual amount of the next bill">
              <Receipt size={14} />
            </button>
          )}
          <button onClick={() => openEdit(item)} className="btn-ghost p-1"><Pencil size={14} /></button>
          <button onClick={() => setDeleteId(item.id)} className="btn-ghost p-1 text-red-500 hover:bg-red-50"><Trash2 size={14} /></button>
        </div>
      </div>

      {/* The actual statement, pinned to one due date. The item's own amount
          stays the estimate every other month falls back to. */}
      {override && billEditId !== item.id && (
        <div className="mt-1 flex items-center gap-2 text-xs">
          <span className="text-indigo-600 dark:text-indigo-300 font-medium">
            Actual {fmt(actual!)} due {new Date(dueDate! + "T12:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric" })}
          </span>
          <span className={variance > 0 ? "text-red-500" : variance < 0 ? "text-emerald-600" : "text-gray-400"}>
            {variance === 0 ? "as projected" : `${variance > 0 ? "+" : "−"}${fmt(Math.abs(variance))} vs projected ${fmt(projected)}`}
          </span>
          <button onClick={() => clearBillMut.mutate(override.id)} className="text-gray-400 hover:text-red-500">clear</button>
        </div>
      )}

      {/* Matched/Pending/Skipped for a floating item in the selected month --
          its real date varies, so unlike a fixed-day bill there's no due
          date to show a badge off; this is the only place that state shows. */}
      {item.is_floating && (
        <div className="mt-1.5 flex items-center gap-2 text-xs">
          {floatingStatusValue === "matched" && (
            <span className="text-emerald-600 dark:text-emerald-400 font-medium">
              Matched: {fmt(fs.matched_amount)} on {fmtDate(fs.matched_date)}
              {floatingVariance !== 0 && (
                <span className={floatingVariance > 0 ? "text-red-500 ml-1" : "text-emerald-600 ml-1"}>
                  (variance {floatingVariance > 0 ? "+" : "−"}{fmt(Math.abs(floatingVariance))})
                </span>
              )}
            </span>
          )}
          {floatingStatusValue === "skipped" && (
            <span className="text-gray-400">Skipped this month</span>
          )}
          {floatingStatusValue === "pending" && (
            <span className="text-amber-600 dark:text-amber-400">Pending — expected this month</span>
          )}
          {floatingStatusValue !== "matched" && (
            <button
              type="button"
              disabled={skipBusy}
              className="btn-ghost px-1.5 py-0.5 text-xs"
              onClick={() => (floatingStatusValue === "skipped"
                ? unskipMut.mutate({ itemId: item.id, year, month })
                : skipMut.mutate({ itemId: item.id, year, month }))}
            >
              {floatingStatusValue === "skipped" ? "Unskip" : "Skip this month"}
            </button>
          )}
        </div>
      )}

      {billEditId === item.id && (
        <div className="mt-2 flex flex-wrap items-center gap-2 bg-indigo-50 dark:bg-indigo-900/15 rounded-md px-3 py-2">
          <span className="text-xs text-gray-600 dark:text-gray-300">
            Actual bill due {new Date(dueDate! + "T12:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric" })}
          </span>
          <input type="number" step="0.01" autoFocus className="input py-1 text-sm w-28 text-right"
            placeholder={String(projected)} value={billAmt} onChange={e => setBillAmt(e.target.value)} />
          <button className="btn-primary text-xs px-2 py-1" disabled={!billAmt || setBillMut.isPending}
            onClick={() => setBillMut.mutate({ recurring_item_id: item.id, due_date: dueDate, actual_amount: parseFloat(billAmt) })}>
            {setBillMut.isPending ? "Saving…" : "Save"}
          </button>
          <button className="text-xs text-gray-400 hover:text-gray-600" onClick={() => setBillEditId(null)}>Cancel</button>
          <span className="text-xs text-gray-400">projected {fmt(projected)}</span>
        </div>
      )}
      </div>
    );
  }

  /** Monthly/weekly/biweekly items first (existing day-of-month sort), then a
   *  thin "Quarterly & yearly" divider, then those items (same sort). Used by
   *  both the Checking Expenses and Credit Card Charges lists. */
  function MonthlyFirstList({ items: allItems, emptyLabel, list }: { items: any[]; emptyLabel: string; list: "checking" | "card" }) {
    if (allItems.length === 0) {
      return <p className="text-sm text-gray-400 py-4 text-center">{emptyLabel}</p>;
    }
    const { groups, rest: items } = splitGrouped(
      [...allItems].sort((a: any, b: any) => a.day_of_month - b.day_of_month),
      breakdown?.list_groups ?? [],
      list,
    );
    const monthlyFirst = items
      .filter((i: any) => i.frequency === "monthly" || i.frequency === "weekly" || i.frequency === "biweekly")
      .sort((a: any, b: any) => a.day_of_month - b.day_of_month);
    const periodic = items
      .filter((i: any) => i.frequency === "quarterly" || i.frequency === "yearly")
      .sort((a: any, b: any) => a.day_of_month - b.day_of_month);
    return (
      <>
        {groups.map((g) => {
          const key = `${list}:${g.category_id}`;
          const isOpen = openGroups.has(key);
          return (
            <div key={key} className="border-b border-gray-100 dark:border-gray-800">
              <button
                type="button"
                onClick={() => toggleGroup(key)}
                aria-expanded={isOpen}
                aria-controls={`recurring-group-${key.replace(":", "-")}`}
                className="flex w-full items-center justify-between gap-2 rounded py-2 text-sm font-medium focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
              >
                <span className="flex min-w-0 items-center gap-1 text-gray-900 dark:text-white">
                  {isOpen ? <ChevronDown size={14} className="shrink-0" /> : <ChevronRight size={14} className="shrink-0" />}
                  <span className="truncate">{g.name}</span>
                  <span className="shrink-0 text-xs font-normal text-gray-400">{g.items.length} {g.items.length === 1 ? "item" : "items"}</span>
                </span>
                <span className="shrink-0 tabular-nums text-gray-700 dark:text-gray-300">{maskIfHidden(balancesHidden, fmt(g.monthly))}/mo</span>
              </button>
              <div id={`recurring-group-${key.replace(":", "-")}`} hidden={!isOpen}>
                {isOpen && g.items.map((i: any) => <ItemRow key={i.id} item={i} />)}
              </div>
            </div>
          );
        })}
        {groups.length > 0 && items.length > 0 && (
          <div className="my-2 flex items-center gap-2">
            <span className="h-px flex-1 bg-gray-100 dark:bg-gray-800" />
            <span className="shrink-0 text-xs font-medium uppercase tracking-wide text-gray-400">Everything else</span>
            <span className="h-px flex-1 bg-gray-100 dark:bg-gray-800" />
          </div>
        )}
        {monthlyFirst.map((i: any) => <ItemRow key={i.id} item={i} />)}
        {periodic.length > 0 && (
          <div className="my-2 flex items-center gap-2">
            <span className="h-px flex-1 bg-gray-100 dark:bg-gray-800" />
            <span className="shrink-0 text-xs font-medium uppercase tracking-wide text-gray-400">Quarterly &amp; yearly</span>
            <span className="h-px flex-1 bg-gray-100 dark:bg-gray-800" />
          </div>
        )}
        {periodic.map((i: any) => <ItemRow key={i.id} item={i} />)}
      </>
    );
  }

  return (
    <div className="space-y-6 tap-44">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-xl font-bold text-gray-900 flex items-center gap-1.5">Recurring Items <button onClick={() => setShowHelp(true)} className="text-gray-400 hover:text-indigo-500 font-normal"><HelpCircle size={15} /></button></h2>
          <p className="text-sm text-gray-500">Income and bills that repeat monthly</p>
        </div>
        <button onClick={openNew} className="btn-primary whitespace-nowrap shrink-0"><Plus size={16} /> Add Item</button>
      </div>

      <BillsToConfirm />
      <AmountDrift />

      <TriageInbox />

      <RecurringSummaryStrip
        incomeItems={income}
        onEdit={openEdit}
        onDelete={(id) => setDeleteId(id)}
        year={year}
        month={month}
        onShiftMonth={shiftMonth}
      />

      <div className="grid md:grid-cols-2 2xl:grid-cols-3 gap-6">
        <RecurringCategoryRollup groups={breakdown?.by_category ?? []} />
        <RecurringOwnerRollup groups={breakdown?.by_owner ?? []} />
        <RecurringAccountRollup groups={breakdown?.by_account ?? []} />
      </div>

      {/* Ongoing vs. temporary. A device payment that rolls off in 8 months
          isn't what life costs -- blending the two overstates the future. */}
      {breakdown && (breakdown.ongoing.length > 0 || breakdown.ending.length > 0) && (
        <div className="card">
          <h3 className="font-semibold text-gray-900 dark:text-white mb-3 flex items-center gap-2">
            <CalendarClock size={16} className="text-indigo-500" /> Ongoing vs. Temporary
          </h3>
          <div className="grid grid-cols-2 gap-4 mb-4">
            <div>
              <p className="text-xs text-gray-500 dark:text-gray-400 uppercase tracking-wide">Ongoing</p>
              <p className="text-lg font-bold tabular-nums text-gray-900 dark:text-white">{fmt(breakdown.ongoing_monthly)}/mo</p>
              <p className="text-xs text-gray-400">{breakdown.ongoing.length} items with no end date</p>
            </div>
            <div>
              <p className="text-xs text-gray-500 dark:text-gray-400 uppercase tracking-wide">Temporary</p>
              <p className="text-lg font-bold tabular-nums text-amber-600 dark:text-amber-400">{fmt(breakdown.ending_monthly)}/mo</p>
              <p className="text-xs text-gray-400">{breakdown.ending.length} items that roll off</p>
            </div>
          </div>
          {breakdown.ending.length > 0 && (
            <div className="border-t border-gray-100 dark:border-gray-700 pt-3">
              <p className="text-xs font-semibold text-gray-500 dark:text-gray-400 uppercase tracking-wide mb-2">Rolls off</p>
              <div className="space-y-1.5">
                {breakdown.ending.map((i: any) => (
                  <div key={i.id} className="flex items-baseline justify-between gap-3 text-sm">
                    <span className="text-gray-700 dark:text-gray-300 truncate">{i.name}</span>
                    <span className="shrink-0 text-xs text-gray-400 tabular-nums">
                      {i.months_remaining === 0
                        ? "ended"
                        : `${endMonthLabel(i.end_date)} · ${i.months_remaining} mo left`}
                      <span className="ml-2 text-green-600 dark:text-green-400">frees {fmt(i.monthly_equivalent)}/mo</span>
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Detected patterns */}
      {visibleSuggestions.length > 0 && (
        <div className="card">
          <h3 className="font-semibold text-gray-900 dark:text-white mb-1 flex items-center gap-2">
            <Sparkles size={16} className="text-indigo-500" />
            Suggested Recurring Items
          </h3>
          <p className="text-xs text-gray-500 dark:text-gray-400 mb-3">
            Detected from your transaction history — add any that should be tracked.
          </p>
          <div className="space-y-2">
            {visibleSuggestions.map((s: any) => (
              <div key={s.description} className="py-2 border-b border-gray-50 dark:border-gray-800 last:border-0">
              <div className="flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <p className="text-sm font-medium text-gray-900 dark:text-white truncate">{s.description}</p>
                  <p className="text-xs text-gray-400 dark:text-gray-400 capitalize">{s.frequency} · {s.occurrences} occurrences</p>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <span className="text-sm font-semibold text-red-600 dark:text-red-400 tabular-nums">
                    -{fmt(parseFloat(s.median_amount))}
                  </span>
                  <button
                    onClick={() => {
                      const amount = parseFloat(s.median_amount).toFixed(2);
                      setForm({
                        ...emptyForm,
                        name: s.description,
                        amount,
                        type: "expense",
                        frequency: s.frequency,
                        account_id: accounts[0]?.id?.toString() ?? "",
                      });
                      setEditItem(null);
                      setEssentialTouched(false);
                      setShowForm(true);
                    }}
                    className="btn-primary py-1 px-2 text-xs"
                  >
                    Add
                  </button>
                  {/* The common case for a detected descriptor is that the bill
                      is ALREADY tracked under a friendlier name -- adding it
                      again makes a near-duplicate. */}
                  <button
                    onClick={() => { setLinkFor(linkFor === s.description ? null : s.description); setLinkItemId(""); setLinkResult(null); }}
                    className="btn-secondary py-1 px-2 text-xs"
                    title="Attach this to a recurring item you already have"
                  >
                    Link
                  </button>
                  <button
                    onClick={() => {
                      const next = new Set([...dismissedSuggestions, s.description]);
                      setDismissedSuggestions(next);
                      try { sessionStorage.setItem("dismissedSuggestions", JSON.stringify([...next])); } catch {}
                    }}
                    className="text-gray-300 dark:text-gray-400 hover:text-gray-500 dark:hover:text-gray-400"
                    title="Dismiss"
                  >
                    <X size={14} />
                  </button>
                </div>
              </div>

              {linkFor === s.description && (
                <div className="mt-2 flex flex-wrap items-center gap-2 bg-indigo-50 dark:bg-indigo-900/15 rounded-md px-3 py-2">
                  <span className="text-xs text-gray-600 dark:text-gray-300">Link to</span>
                  <select className="input py-1 text-sm w-56" value={linkItemId}
                    onChange={e => setLinkItemId(e.target.value)}>
                    <option value="">Choose an existing item…</option>
                    <RecurringOptions items={items as any[]} filter={(i: any) => i.type !== "income"} />
                  </select>
                  <button className="btn-primary text-xs px-2 py-1"
                    disabled={!linkItemId || linkMut.isPending}
                    onClick={() => linkMut.mutate({ itemId: Number(linkItemId), pattern: s.description })}>
                    {linkMut.isPending ? "Linking…" : "Link"}
                  </button>
                  <button className="text-xs text-gray-400 hover:text-gray-600" onClick={() => setLinkFor(null)}>Cancel</button>
                  <p className="w-full text-xs text-gray-500 dark:text-gray-400">
                    Files past matches under that item and adds a rule so future ones classify on arrival.
                  </p>
                </div>
              )}
              </div>
            ))}
            {linkResult && (
              <p className="text-xs text-emerald-600 dark:text-emerald-400 pt-1">{linkResult}</p>
            )}
          </div>
        </div>
      )}

      <RecurringGroupPicker />

      <div className="grid md:grid-cols-2 gap-6">
        <div className="card">
          <h3 className="font-semibold text-gray-900 dark:text-white mb-3 flex items-center gap-2"><TrendingDown size={16} className="text-red-500" /> Checking Expenses ({checkingExpenses.length})</h3>
          <MonthlyFirstList items={checkingExpenses} emptyLabel="No checking expenses yet" list="checking" />
        </div>
        {(ccCharges.length > 0 || ccPayments.length > 0) && (
          <div className="card">
            <h3 className="font-semibold text-gray-900 dark:text-white mb-3 flex items-center gap-2"><CreditCard size={16} className="text-purple-500" /> Credit Card Charges ({ccCharges.length})</h3>
            <MonthlyFirstList items={ccCharges} emptyLabel="No recurring CC charges yet" list="card" />
          </div>
        )}
      </div>

      {ccPayments.length > 0 && (
        <div className="card">
          <h3 className="font-semibold text-gray-900 dark:text-white mb-3 flex items-center gap-2"><CreditCard size={16} className="text-blue-500" /> Credit Card Payments ({ccPayments.length})</h3>
          {ccPayments.sort((a: any, b: any) => a.day_of_month - b.day_of_month).map((i: any) => <ItemRow key={i.id} item={i} />)}
        </div>
      )}

      {inactive.length > 0 && (
        <div className="card opacity-60">
          <h3 className="font-semibold text-gray-500 mb-3">Inactive ({inactive.length})</h3>
          {inactive.map((i: any) => <ItemRow key={i.id} item={i} />)}
        </div>
      )}

      {/* Add/Edit form modal */}
      {showForm && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4">
          <div className="card w-full max-w-md max-h-[90vh] overflow-y-auto">
            <div className="flex justify-between items-center mb-5">
              <h3 className="font-bold text-gray-900">{editItem ? "Edit Recurring Item" : "Add Recurring Item"}</h3>
              <button onClick={() => setShowForm(false)} className="btn-ghost p-1"><X size={18} /></button>
            </div>
            <form onSubmit={submit} className="space-y-3">
              <div>
                <label className="label">Type</label>
                <div className="flex rounded-lg bg-gray-100 p-1">
                  {([["income", "Income"], ["expense", "Expense"], ...(editItem?.type === "credit_card_payment" ? [["credit_card_payment", "CC Payment"]] : [])] as [string, string][]).map(([val, label]) => (
                    <button key={val} type="button" onClick={() => setForm({ ...form, type: val })}
                      className={`flex-1 py-1.5 text-sm font-medium rounded-md transition-colors ${form.type === val ? "bg-white dark:bg-[#3a4256] shadow-sm text-gray-900 dark:text-white" : "text-gray-500 dark:text-gray-300"}`}>
                      {label}
                    </button>
                  ))}
                </div>
              </div>
              {form.type === "credit_card_payment" && (
                <div>
                  <label className="label">Credit Card</label>
                  <select className="input" value={form.card_id} onChange={e => setForm({ ...form, card_id: e.target.value })} required>
                    <option value="">Select card…</option>
                    {activeCards.map((c: any) => <option key={c.id} value={c.id}>{c.name}</option>)}
                  </select>
                </div>
              )}
              {form.type === "expense" && activeCards.length > 0 && (
                <div>
                  <label className="label">Charge to Credit Card <span className="text-gray-400 font-normal">(optional — leave blank for checking)</span></label>
                  <select className="input" value={form.card_id} onChange={e => setForm({ ...form, card_id: e.target.value })}>
                    <option value="">Checking / No card</option>
                    {activeCards.map((c: any) => <option key={c.id} value={c.id}>{c.name}</option>)}
                  </select>
                </div>
              )}
              <div>
                <label className="label">Frequency</label>
                <div className="flex rounded-lg bg-gray-100 p-1">
                  {["monthly", "quarterly", "yearly"].map(f => (
                    <button key={f} type="button" onClick={() => setForm({ ...form, frequency: f, is_floating: f === "monthly" ? form.is_floating : false })}
                      className={`flex-1 py-1.5 text-sm font-medium rounded-md transition-colors capitalize ${form.frequency === f ? "bg-white dark:bg-[#3a4256] shadow-sm text-gray-900 dark:text-white" : "text-gray-500 dark:text-gray-300"}`}>
                      {f}
                    </button>
                  ))}
                </div>
              </div>
              {(form.frequency === "yearly" || form.frequency === "quarterly") && (
                <div>
                  <label className="label">{form.frequency === "quarterly" ? "First month of cycle" : "Month"}</label>
                  <select className="input" value={form.month_of_year} onChange={e => setForm({ ...form, month_of_year: e.target.value })} required>
                    {MONTHS.map((m, i) => <option key={i + 1} value={i + 1}>{m}</option>)}
                  </select>
                  {form.frequency === "quarterly" && (
                    <p className="text-xs text-gray-400 mt-1">Charges this month and every third month after it.</p>
                  )}
                </div>
              )}
              <div>
                <label className="label">Runs in</label>
                <div className="flex flex-wrap gap-1" role="group" aria-label="Months this bill runs in">
                  {MONTH_SHORT.map((m, i) => {
                    const on = form.active_months.includes(i + 1);
                    return (
                      <button key={m} type="button" aria-pressed={on}
                        onClick={() => setForm({ ...form, active_months: on ? form.active_months.filter((x: number) => x !== i + 1) : [...form.active_months, i + 1] })}
                        className={`px-2 py-1 text-xs font-medium rounded-md border transition-colors ${on ? "bg-indigo-600 border-indigo-600 text-white" : "bg-white dark:bg-[#3a4256] border-gray-200 dark:border-gray-600 text-gray-500 dark:text-gray-300"}`}>
                        {m}
                      </button>
                    );
                  })}
                </div>
                {hasNoMonthsSelected(form.active_months)
                  ? <p role="alert" className="text-xs text-red-500 mt-1">Pick at least one month</p>
                  : <p className="text-xs text-gray-400 mt-1">Bill only runs in the selected months — e.g. lawn care Apr–Nov</p>}
              </div>
              <div><label className="label">Name</label><input className="input" placeholder="Electric Company" value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} required /></div>
              <div><label className="label">Amount</label><input type="number" step="0.01" className="input" placeholder="180.00" value={form.amount} onChange={e => setForm({ ...form, amount: e.target.value })} required /></div>
              <div>
                <label className="label">{form.type === "income" ? "Account" : "Pay From Account"}</label>
                <select className="input" value={form.account_id} onChange={e => setForm({ ...form, account_id: e.target.value })} required>
                  <option value="">Select…</option>
                  <AccountOptions accounts={accounts as any[]} />
                </select>
              </div>
              <div>
                <label className="label">Category</label>
                <select className="input" value={form.category_id} onChange={e => {
                  const category_id = e.target.value;
                  // Create-time default only: a brand-new item (editItem ===
                  // null) that the user hasn't manually marked Essential yet
                  // picks up the selected category's !is_discretionary as a
                  // starting point. Editing an existing item's category must
                  // never touch is_essential, which editItem === null already
                  // guarantees here.
                  if (editItem === null && !essentialTouched) {
                    if (category_id === "") {
                      // "None" / uncategorized defaults to essential.
                      setForm({ ...form, category_id, is_essential: true });
                      return;
                    }
                    const cat = allCats.find((c: any) => String(c.id) === category_id);
                    if (cat) {
                      setForm({ ...form, category_id, is_essential: !cat.is_discretionary });
                      return;
                    }
                  }
                  setForm({ ...form, category_id });
                }}>
                  <option value="">None</option>
                  <CategoryOptions categories={categories as any[]}
                    type={form.type === "credit_card_payment" ? "expense" : form.type} />
                </select>
              </div>
              <div>
                <label className="label">Owner</label>
                <select className="input" value={form.owner_id} onChange={e => handleOwnerChange(e.target.value)} disabled={createOwnerMut.isPending}>
                  <option value="">Family</option>
                  {byName(householdMembers as any[]).map((m: any) => <option key={m.id} value={m.id}>{m.name}</option>)}
                  <option value="__add_person__">+ Add person</option>
                </select>
              </div>
              <div>
                <label className="label">Day of Month (0 = last day)</label>
                <input type="number" min="0" max="31" className="input" value={form.day_of_month} onChange={e => setForm({ ...form, day_of_month: e.target.value })} required />
              </div>
              {/* Monthly-only: matches both matchers' (import_service.py /
                  card_recurring_match.py) and the skip endpoint's existing
                  is_floating-implies-monthly scope. A weekly/biweekly item
                  firing several times a month has no single "anywhere in
                  the month" occurrence to match against, so the checkbox
                  itself must not be reachable off-monthly -- not just left
                  to the matchers to silently ignore. The frequency toggle
                  above forces is_floating back to false the moment the
                  frequency moves away from monthly, and submit() re-checks
                  this same condition as a last line of defense. */}
              {form.type === "expense" && form.frequency === "monthly" && (
                <label className="flex items-center gap-2 text-sm text-gray-700 dark:text-gray-300">
                  <input type="checkbox" checked={form.is_floating} onChange={e => setForm({ ...form, is_floating: e.target.checked })} />
                  Floating (date varies — matches anywhere in the month)
                </label>
              )}
              {form.type === "expense" && (
                <label className="flex items-center gap-2 text-sm text-gray-700 dark:text-gray-300">
                  <input type="checkbox" checked={form.is_essential}
                    onChange={e => { setEssentialTouched(true); setForm({ ...form, is_essential: e.target.checked }); }} />
                  Essential (always keep paying this)
                </label>
              )}
              {form.type === "expense" && form.frequency === "monthly" && !form.card_id && (
                <div>
                  <label className="label">Statement arrives around day <span className="text-gray-400 font-normal">(optional)</span></label>
                  <input type="number" min="1" max="31" className="input" placeholder="17" value={form.statement_day} onChange={e => setForm({ ...form, statement_day: e.target.value })} />
                </div>
              )}
              {editItem && form.type === "expense" && (
                <label className="flex items-center gap-2 text-sm text-gray-700 dark:text-gray-300">
                  <input type="checkbox" checked={form.amount_varies} onChange={e => setForm({ ...form, amount_varies: e.target.checked })} />
                  Amount varies (don't ask when payments differ)
                </label>
              )}
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="label">Upcoming amount change <span className="text-gray-400 font-normal">(optional)</span></label>
                  <input type="number" step="0.01" className="input" placeholder="New amount, e.g. 225.00" value={form.pending_amount} onChange={e => setForm({ ...form, pending_amount: e.target.value })} />
                </div>
                <div>
                  <label className="label">New amount starts</label>
                  <input type="date" className="input" value={form.pending_amount_effective_date} onChange={e => setForm({ ...form, pending_amount_effective_date: e.target.value })} />
                </div>
                <p className="col-span-2 text-[13px] text-gray-500 dark:text-gray-400">Use this when the payment amount will change on a future date, like a price increase. Leave blank if it stays the same.</p>
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div><label className="label">Start Date</label><input type="date" className="input" value={form.start_date} onChange={e => setForm({ ...form, start_date: e.target.value })} required /></div>
                <div><label className="label">End Date (optional)</label><input type="date" className="input" value={form.end_date} onChange={e => setForm({ ...form, end_date: e.target.value })} /></div>
              </div>
              <div><label className="label">Notes</label><input className="input" value={form.notes} onChange={e => setForm({ ...form, notes: e.target.value })} /></div>
              <div className="flex gap-3 pt-2">
                <button type="submit" disabled={hasNoMonthsSelected(form.active_months)} className="btn-primary flex-1 disabled:opacity-50 disabled:cursor-not-allowed">{editItem ? "Save" : "Add"}</button>
                <button type="button" onClick={() => setShowForm(false)} className="btn-secondary flex-1">Cancel</button>
              </div>
            </form>
          </div>
        </div>
      )}

      {deleteId && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4">
          <div className="card w-full max-w-sm text-center">
            <h3 className="font-bold text-gray-900 mb-1">Deactivate this item?</h3>
            <p className="text-sm text-gray-500 mb-5">It won't appear in future forecasts but history is kept.</p>
            <div className="flex gap-3">
              <button onClick={() => deleteMut.mutate(deleteId)} className="btn-danger flex-1">Deactivate</button>
              <button onClick={() => setDeleteId(null)} className="btn-secondary flex-1">Cancel</button>
            </div>
          </div>
        </div>
      )}
      {showHelp && <HelpPanel title="Recurring Items" body={"Recurring items drive the forecast engine and calendar.\n\nEach item has a day of the month, amount, and type (income or expense). Monthly items fire every month; yearly items fire in their designated month.\n\nItems falling on a weekend are automatically shifted to the preceding Friday in the forecast."} onClose={() => setShowHelp(false)} />}
    </div>
  );
}
