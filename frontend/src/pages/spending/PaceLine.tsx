import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer } from "recharts";
import { spendingApi } from "../../api";
import { fmt } from "../../lib/utils";
import { maskMoneyText } from "../../lib/maskMoney";
import { useBalancesHidden } from "../../store/balanceVisibility";
import { pacePoints, paceLabel, projection, monthTotalFor } from "../../lib/spendingPace";

interface Props {
  accountId?: number;
  cardId?: number;
  variableOnly: boolean;
}

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const iso = (y: number, m: number, d: number) => `${y}-${String(m + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;

function axisDollars(v: number): string {
  if (v < 1000) return `$${Math.round(v)}`;
  return `$${(v / 1000).toFixed(v < 10000 ? 1 : 0)}k`;
}

/**
 * Cumulative spend this month (solid) against last month (dotted), aligned by
 * day number. Always the current calendar month vs the one before it,
 * whatever date range the rest of the page is showing.
 */
export default function PaceLine({ accountId, cardId, variableOnly }: Props) {
  const hidden = useBalancesHidden();
  const money = (v: number) => maskMoneyText(hidden, fmt(v));
  const dark = document.documentElement.classList.contains("dark");
  const grid = dark ? "#3a4051" : "#e5e7eb";
  const tick = dark ? "#8f99a8" : "#6b7280";
  const accent = dark ? "#a5b4fc" : "#6366f1";

  const now = new Date();
  const y = now.getFullYear();
  const m = now.getMonth();
  const todayDay = now.getDate();
  const daysInMonth = new Date(y, m + 1, 0).getDate();
  const prevY = m === 0 ? y - 1 : y;
  const prevM = m === 0 ? 11 : m - 1;
  const prevDays = new Date(prevY, prevM + 1, 0).getDate();

  const { data: curRaw } = useQuery<any[]>({
    queryKey: ["spending-daily", iso(y, m, 1), accountId, cardId, variableOnly],
    queryFn: () => spendingApi.daily(iso(y, m, 1), iso(y, m, daysInMonth), accountId, cardId, variableOnly),
  });
  const { data: prevRaw } = useQuery<any[]>({
    queryKey: ["spending-daily", iso(prevY, prevM, 1), accountId, cardId, variableOnly],
    queryFn: () => spendingApi.daily(iso(prevY, prevM, 1), iso(prevY, prevM, prevDays), accountId, cardId, variableOnly),
  });

  // Displayed totals are the backend's own figures (same call as the Monthly
  // bar and the Daily tab); the daily rows above only draw the lines.
  const curKey = `${y}-${String(m + 1).padStart(2, "0")}`;
  const prevKey = `${prevY}-${String(prevM + 1).padStart(2, "0")}`;
  const { data: curMonthly } = useQuery<any[]>({
    queryKey: ["spending-monthly", iso(y, m, 1), iso(y, m, todayDay), accountId, cardId, variableOnly],
    queryFn: () => spendingApi.monthly(iso(y, m, 1), iso(y, m, todayDay), accountId, cardId, variableOnly),
  });
  const { data: prevMonthly } = useQuery<any[]>({
    queryKey: ["spending-monthly", iso(prevY, prevM, 1), iso(prevY, prevM, prevDays), accountId, cardId, variableOnly],
    queryFn: () => spendingApi.monthly(iso(prevY, prevM, 1), iso(prevY, prevM, prevDays), accountId, cardId, variableOnly),
  });

  const calc = useMemo(() => {
    if (!curRaw || !prevRaw || !curMonthly || !prevMonthly) return null;
    const toRows = (rows: any[]) => rows.map((r) => ({ date: r.date, total: parseFloat(r.total) }));
    const cur = toRows(curRaw);
    const prev = toRows(prevRaw);
    const spent = monthTotalFor(curMonthly, curKey);
    const prevTotal = monthTotalFor(prevMonthly, prevKey);
    const prevName = MONTHS[prevM];
    return {
      points: pacePoints(cur, prev, todayDay),
      spent,
      prevTotal,
      prevName,
      proj: projection(spent, todayDay, daysInMonth, prevTotal, prevName),
    };
  }, [curRaw, prevRaw, curMonthly, prevMonthly, curKey, prevKey, todayDay, daysInMonth, prevM]);

  if (!calc) return null;
  const { points, spent, prevName, proj } = calc;
  const pill = paceLabel(spent, proj);
  const pillCls = {
    less: "bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-300",
    more: "bg-amber-100 text-amber-800 dark:bg-amber-900/30 dark:text-amber-300",
    neutral: "bg-gray-100 text-gray-700 dark:bg-gray-700/50 dark:text-[#c4ccd8]",
  };

  return (
    <div className="card">
      <div className="flex flex-wrap items-baseline justify-between gap-2 mb-2">
        <div>
          <h3 className="font-semibold text-gray-900 dark:text-[#c4ccd8]">Pace this month</h3>
          <p className="text-sm text-gray-500 dark:text-[#8f99a8]">
            <span className="tabular-nums font-medium text-gray-900 dark:text-[#c4ccd8]">{money(spent)}</span> spent so far
          </p>
        </div>
        {pill && (
          <span className={`text-xs font-medium rounded-full px-3 py-1 ${pillCls[pill.tone]}`}>
            {maskMoneyText(hidden, pill.text)}
          </span>
        )}
      </div>
      <ResponsiveContainer width="100%" height={200}>
        <LineChart data={points} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
          <CartesianGrid strokeDasharray="3 3" stroke={grid} />
          <XAxis dataKey="day" tick={{ fontSize: 10, fill: tick }} axisLine={{ stroke: grid }} tickLine={false} interval={4} />
          <YAxis tickFormatter={axisDollars} tick={hidden ? false : { fontSize: 11, fill: tick }} axisLine={false} tickLine={false} width={hidden ? 8 : 48} />
          <Tooltip
            formatter={(v: any, name: any) => [money(Number(v)), name]}
            labelFormatter={(d) => `Day ${d}`}
            contentStyle={{
              background: dark ? "#2a2f3d" : "#ffffff",
              border: `1px solid ${grid}`,
              color: dark ? "#c4ccd8" : "#111827",
              borderRadius: 12,
            }}
          />
          <Line type="monotone" dataKey="previous" name={prevName} stroke={tick} strokeWidth={2} strokeDasharray="2 4" dot={false} connectNulls={false} />
          <Line type="monotone" dataKey="current" name="This month" stroke={accent} strokeWidth={2.5} dot={false} connectNulls={false} />
        </LineChart>
      </ResponsiveContainer>
      <p className="mt-1 text-xs text-gray-400 dark:text-[#8f99a8]">
        <span style={{ color: accent }}>━</span> This month &nbsp; <span>┄</span> {prevName}
      </p>
    </div>
  );
}
