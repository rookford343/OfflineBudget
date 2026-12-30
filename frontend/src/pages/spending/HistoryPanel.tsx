import { useEffect, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import { BarChart, Bar, Cell, XAxis, YAxis, CartesianGrid, Tooltip, ReferenceLine, ResponsiveContainer } from "recharts";
import { X } from "lucide-react";
import { spendingApi } from "../../api";
import { fmt } from "../../lib/utils";
import { maskMoneyText } from "../../lib/maskMoney";
import { useBalancesHidden } from "../../store/balanceVisibility";
import { vsAveragePct } from "../../lib/spendingPace";
import { useIsDarkMode } from "../../store/theme";
import { monthLabel, spendingChartTheme } from "../../lib/spendingChartTheme";

export type HistoryTarget =
  | { kind: "category"; id: number; name: string }
  | { kind: "merchant"; name: string };

interface Props {
  target: HistoryTarget;
  accountId?: number;
  cardId?: number;
  variableOnly: boolean;
  onClose: () => void;
}

interface History {
  name: string;
  months: { month: string; total: string }[];
  average: string | null;
  pace_average?: string | null;
  top: { name: string; total: string; count: number }[] | null;
  recent: { date: string; description: string; amount: string; source: string }[] | null;
}

const MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const monthAbbr = (ym: string) => MONTH_ABBR[Number(ym.slice(5, 7)) - 1] ?? ym;

function axisDollars(v: number): string {
  if (v < 1000) return `$${Math.round(v)}`;
  return `$${(v / 1000).toFixed(v < 10000 ? 1 : 0)}k`;
}

/** Twelve months of spend for one category or merchant, against its own average. */
export default function HistoryPanel({ target, accountId, cardId, variableOnly, onClose }: Props) {
  const hidden = useBalancesHidden();
  const money = (v: number | string) => maskMoneyText(hidden, fmt(v));
  const dark = useIsDarkMode();
  const th = spendingChartTheme(dark);
  const { grid, tick, barFill, curFill, avgStroke } = th;

  const key = target.kind === "category" ? target.id : target.name;

  // Bring the panel into view whenever it opens or switches target, from any opener.
  const panelRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    panelRef.current?.scrollIntoView?.({ behavior: reduce ? "auto" : "smooth", block: "start" });
  }, [target.kind, key]);
  const { data, isLoading, isError } = useQuery<History>({
    queryKey: ["spending-history", target.kind, key, accountId, cardId, variableOnly],
    queryFn: () =>
      target.kind === "category"
        ? spendingApi.categoryHistory(target.id, accountId, cardId, variableOnly)
        : spendingApi.merchantHistory(target.name, accountId, cardId, variableOnly),
  });

  const rows = (data?.months ?? []).map((m) => ({ month: m.month, label: monthAbbr(m.month), total: parseFloat(m.total) }));
  const avg = data?.average != null ? parseFloat(data.average) : null;
  const current = rows.length ? rows[rows.length - 1] : null;
  // The pill uses the same prorated basis as What changed; the dashed line keeps the plain average.
  const pace = data?.pace_average != null ? parseFloat(data.pace_average) : null;
  const pct = current ? vsAveragePct(current.total, pace) : null;

  return (
    <div ref={panelRef} className="card scroll-mt-4" data-testid="history-panel">
      <div className="flex items-start justify-between gap-3 mb-2">
        <div className="min-w-0">
          <h3 className="font-semibold text-gray-900 dark:text-[#c4ccd8] truncate">{data?.name ?? target.name}</h3>
          <p className="text-sm text-gray-600 dark:text-[#b4bcc8]">Last 12 months{variableOnly ? " · variable only" : ""}</p>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          {pct !== null && (
            <span
              className={`text-sm font-semibold rounded-full px-3 py-1 ${
                pct > 0
                  ? "bg-red-100 text-red-800 dark:bg-red-500/20 dark:text-red-200"
                  : "bg-green-100 text-green-800 dark:bg-green-500/20 dark:text-green-200"
              }`}
            >
              {pct > 0 ? "+" : ""}{pct}% vs usual
            </span>
          )}
          <button onClick={onClose} aria-label="Close history" className="btn-ghost p-1 text-gray-400 hover:text-gray-600">
            <X size={16} />
          </button>
        </div>
      </div>

      {isLoading && <p className="py-6 text-center text-sm text-gray-400">Loading…</p>}
      {isError && <p className="py-6 text-center text-sm text-gray-400">Couldn't load history.</p>}

      {data && (
        <>
          <ResponsiveContainer width="100%" height={180}>
            <BarChart data={rows} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke={grid} vertical={false} />
              <XAxis dataKey="label" tick={{ fontSize: th.tickSize, fill: tick }} axisLine={{ stroke: grid }} tickLine={false} interval={0} />
              <YAxis
                tickFormatter={axisDollars}
                tick={hidden ? false : { fontSize: th.tickSize, fill: tick }}
                axisLine={false}
                tickLine={false}
                width={hidden ? 8 : 50}
              />
              <Tooltip
                cursor={{ fill: th.cursor }}
                formatter={(v: any) => [money(Number(v)), "Spent"]}
                labelFormatter={(_, p: any) => monthLabel(p?.[0]?.payload?.month ?? "")}
                contentStyle={{
                  background: th.tooltipBg,
                  border: `1px solid ${grid}`,
                  color: th.text,
                  borderRadius: 12,
                  fontSize: 13,
                }}
                labelStyle={{ color: th.text, fontWeight: 600 }}
                itemStyle={{ color: th.text, fontWeight: 700 }}
              />
              {avg !== null && (
                <ReferenceLine
                  y={avg}
                  stroke={avgStroke}
                  strokeDasharray="4 4"
                  label={{ value: `avg ${money(avg)}`, position: "insideTopLeft", fontSize: th.tickSize, fontWeight: 600, fill: th.avgLabel }}
                />
              )}
              <Bar dataKey="total" radius={[3, 3, 0, 0]}>
                {rows.map((r, i) => (
                  <Cell key={r.month} fill={i === rows.length - 1 ? curFill : barFill} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>

          {data.top && (
            <div className="mt-3">
              <h4 className="text-xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2">Top merchants</h4>
              {data.top.length === 0 && <p className="text-sm text-gray-400">No merchants in this range.</p>}
              <div className="space-y-1">
                {data.top.map((t) => (
                  <div key={t.name} className="flex items-baseline justify-between gap-3 text-sm">
                    <span className="truncate text-gray-700 dark:text-gray-300">{t.name}</span>
                    <span className="shrink-0 tabular-nums font-medium text-gray-900 dark:text-gray-100">
                      {money(t.total)}
                      <span className="ml-1.5 text-xs font-normal text-gray-400">{t.count}x</span>
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {data.recent && (
            <div className="mt-3">
              <h4 className="text-xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2">Recent charges</h4>
              {data.recent.length === 0 && <p className="text-sm text-gray-400">No recent charges.</p>}
              <div className="space-y-1">
                {data.recent.map((x, i) => (
                  <div key={`${x.date}-${i}`} className="flex items-baseline justify-between gap-3 text-sm">
                    <span className="truncate text-gray-700 dark:text-gray-300">
                      <span className="text-xs text-gray-400 tabular-nums mr-1.5">{x.date.slice(5)}</span>
                      {x.description}
                      {x.source === "card" && (
                        <span className="ml-1.5 text-[10px] uppercase tracking-wide text-gray-400">card</span>
                      )}
                    </span>
                    <span className="shrink-0 tabular-nums font-medium text-red-600 dark:text-red-400">{money(x.amount)}</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
