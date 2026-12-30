import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { spendingApi } from "../../api";
import { fmt } from "../../lib/utils";
import { maskMoneyText } from "../../lib/maskMoney";
import { useBalancesHidden } from "../../store/balanceVisibility";
import { calendarGrid, shade, yearMonths } from "../../lib/calendarGrid";
import { dayCellTextColor } from "../../lib/spendingChartTheme";
import { useIsDarkMode } from "../../store/theme";

interface Props {
  year: number;
  accent: string;
  accountId?: number;
  cardId?: number;
  variableOnly: boolean;
  onPick: (month: number, day: number) => void;
}

const WD = ["S", "M", "T", "W", "T", "F", "S"];
const iso = (y: number, m: number, d: number) => `${y}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;

/** Twelve small month grids for one year, all shaded on one shared scale. Context only. */
export default function YearCalendar({ year, accent, accountId, cardId, variableOnly, onPick }: Props) {
  const dark = useIsDarkMode();
  const hidden = useBalancesHidden();
  const money = (v: number) => maskMoneyText(hidden, fmt(v));
  const now = new Date();
  const todayIso = iso(now.getFullYear(), now.getMonth() + 1, now.getDate());
  const endIso = todayIso < iso(year, 12, 31) ? todayIso : iso(year, 12, 31);

  const { data: raw, isLoading, isError } = useQuery<any[]>({
    queryKey: ["spending-daily-year", year, accountId, cardId, variableOnly, "purchase"],
    queryFn: () => spendingApi.daily(iso(year, 1, 1), endIso, accountId, cardId, variableOnly, true),
  });

  // Backend totals by date; the shared shade scale is the year's single busiest day (a max, not a sum).
  const { byDate, max } = useMemo(() => {
    const byDate = new Map<string, number>();
    let max = 0;
    for (const r of raw ?? []) {
      const v = parseFloat(r.total);
      byDate.set(String(r.date).slice(0, 10), v);
      if (v > max) max = v;
    }
    return { byDate, max };
  }, [raw]);

  if (isLoading) return <p className="py-6 text-center text-sm text-gray-400">Loading…</p>;
  if (isError) return <p className="py-6 text-center text-sm text-gray-400">Couldn't load daily spending.</p>;

  return (
    <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-x-4 gap-y-5" data-testid="year-calendar">
      {yearMonths(year).map(({ month, name }) => (
        <div key={month} className="min-w-0">
          <div className="text-xs font-semibold text-gray-700 dark:text-[#c4ccd8] mb-1">{name}</div>
          <div className="grid grid-cols-7 gap-0.5">
            {WD.map((w, i) => (
              <div key={i} className="text-center text-[9px] uppercase text-gray-600 dark:text-[#b4bcc8]">{w}</div>
            ))}
            {calendarGrid(year, month).map((day, i) => {
              if (day === null) return <div key={i} />;
              const d = iso(year, month, day);
              const future = d > todayIso;
              const total = byDate.get(d) ?? 0;
              const s = shade(total, max);
              const label = `${name} ${day}: ${money(total)}`;
              return (
                <button
                  key={i}
                  type="button"
                  title={label}
                  aria-label={label}
                  disabled={future}
                  onClick={() => onPick(month, day)}
                  style={total > 0 ? { background: `color-mix(in srgb, ${accent} ${Math.round(s * 70)}%, transparent)`, color: dayCellTextColor(accent, s, dark) } : undefined}
                  className={`aspect-square min-w-0 rounded-sm border border-gray-200 dark:border-gray-700 text-[9px] leading-none flex items-center justify-center
                    ${future ? "opacity-30" : ""} ${total > 0 ? "" : "text-gray-800 dark:text-gray-100"}`}
                >
                  {day}
                </button>
              );
            })}
          </div>
        </div>
      ))}
    </div>
  );
}
