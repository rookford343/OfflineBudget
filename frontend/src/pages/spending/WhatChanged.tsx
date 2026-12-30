import { useQuery } from "@tanstack/react-query";
import { spendingApi } from "../../api";
import { fmt } from "../../lib/utils";
import { maskMoneyText } from "../../lib/maskMoney";
import { useBalancesHidden } from "../../store/balanceVisibility";

interface CategoryMove {
  category_id: number;
  category_name: string;
  color: string;
  actual: string;
  average: string;
  delta: string;
  pct: number;
}
interface NewMerchant { name: string; total: string; count: number }
interface LineItem { date: string; description: string; amount: string; source: string }
interface Insights {
  hot: CategoryMove[];
  cooling: CategoryMove[];
  new_merchants: NewMerchant[];
  largest: LineItem | null;
}

interface Props {
  accountId?: number;
  cardId?: number;
  variableOnly: boolean;
}

const CARD = "rounded-xl border p-3 min-w-0";

/**
 * "What changed" cards for the current calendar month: categories running
 * hot or cooling off vs their trailing average, merchants seen for the first
 * time in a year, and the single largest charge. Renders nothing when the
 * month has nothing to say.
 */
export default function WhatChanged({ accountId, cardId, variableOnly }: Props) {
  const hidden = useBalancesHidden();
  const money = (v: string | number) => maskMoneyText(hidden, fmt(v));
  const now = new Date();
  const year = now.getFullYear();
  const month = now.getMonth() + 1;

  const { data } = useQuery<Insights>({
    queryKey: ["spending-insights", year, month, accountId, cardId, variableOnly],
    queryFn: () => spendingApi.insights(year, month, accountId, cardId, variableOnly),
  });

  if (!data) return null;
  const hot = data.hot ?? [];
  const cooling = data.cooling ?? [];
  const merchants = data.new_merchants ?? [];
  const largest = data.largest ?? null;
  if (!hot.length && !cooling.length && !merchants.length && !largest) return null;

  const move = (m: CategoryMove, sign: "+" | "-") => (
    <li key={m.category_id} className="flex items-baseline justify-between gap-2 text-sm">
      <span className="flex items-center gap-2 min-w-0">
        <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ background: m.color }} />
        <span className="truncate text-gray-900 dark:text-[#c4ccd8]">{m.category_name}</span>
      </span>
      <span className="shrink-0 tabular-nums text-xs text-gray-500 dark:text-[#8f99a8]">
        {sign}{Math.round(Math.abs(m.pct) * 100)}% · {money(m.actual)} vs {money(m.average)} avg
      </span>
    </li>
  );

  return (
    <div>
      <h3 className="font-semibold text-gray-900 dark:text-[#c4ccd8] mb-2">What changed this month</h3>
      <div className="grid gap-3 grid-cols-1 sm:grid-cols-2 lg:grid-cols-4">
        {hot.length > 0 && (
          <div className={`${CARD} border-red-200 bg-red-50 dark:border-red-900/50 dark:bg-red-950/20`}>
            <p className="text-xs uppercase tracking-wide text-red-700 dark:text-[#eda2a2] mb-2">Running hot</p>
            <ul className="space-y-1.5">{hot.map((m) => move(m, "+"))}</ul>
          </div>
        )}
        {cooling.length > 0 && (
          <div className={`${CARD} border-green-200 bg-green-50 dark:border-green-900/50 dark:bg-green-950/20`}>
            <p className="text-xs uppercase tracking-wide text-green-700 dark:text-green-300 mb-2">Cooling off</p>
            <ul className="space-y-1.5">{cooling.map((m) => move(m, "-"))}</ul>
          </div>
        )}
        {merchants.length > 0 && (
          <div className={`${CARD} border-indigo-200 bg-indigo-50 dark:border-indigo-900/50 dark:bg-indigo-950/20`}>
            <p className="text-xs uppercase tracking-wide text-indigo-700 dark:text-indigo-300 mb-2">New merchants</p>
            <ul className="space-y-1.5">
              {merchants.map((m) => (
                <li key={m.name} className="flex items-baseline justify-between gap-2 text-sm">
                  <span className="truncate text-gray-900 dark:text-[#c4ccd8]">{m.name}</span>
                  <span className="shrink-0 tabular-nums text-xs text-gray-500 dark:text-[#8f99a8]">
                    {money(m.total)}{m.count > 1 ? ` · ${m.count}×` : ""}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}
        {largest && (
          <div className={`${CARD} border-amber-200 bg-amber-50 dark:border-amber-900/50 dark:bg-amber-950/20`}>
            <p className="text-xs uppercase tracking-wide text-amber-700 dark:text-amber-300 mb-2">Largest charge</p>
            <p className="text-lg font-semibold tabular-nums text-gray-900 dark:text-[#c4ccd8]">{money(largest.amount)}</p>
            <p className="text-sm truncate text-gray-700 dark:text-[#c4ccd8]">{largest.description}</p>
            <p className="text-xs text-gray-500 dark:text-[#8f99a8]">
              {new Date(largest.date + "T12:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric" })} · {largest.source}
            </p>
          </div>
        )}
      </div>
    </div>
  );
}
