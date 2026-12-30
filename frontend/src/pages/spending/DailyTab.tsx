import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { spendingApi } from "../../api";
import { fmt } from "../../lib/utils";
import { maskMoneyText } from "../../lib/maskMoney";
import { useBalancesHidden } from "../../store/balanceVisibility";
import { useIsDarkMode } from "../../store/theme";
import { dayCellTextColor, spendingChartTheme } from "../../lib/spendingChartTheme";
import { calendarGrid, shade } from "../../lib/calendarGrid";
import YearCalendar from "./YearCalendar";
import DailyPatterns from "./DailyPatterns";
import { dailyAverage, daysElapsedInMonth, monthEndForQuery, monthTotalFor } from "../../lib/spendingPace";

interface Props {
  accountId?: number;
  cardId?: number;
  variableOnly: boolean;
}

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const WEEKDAYS = ["S", "M", "T", "W", "T", "F", "S"];
const iso = (y: number, m: number, d: number) => `${y}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;

/**
 * Month calendar of daily spending, each day shaded by how much was spent
 * relative to the busiest day. Click a day to list its lines. Context only.
 */
export default function DailyTab({ accountId, cardId, variableOnly }: Props) {
  const hidden = useBalancesHidden();
  const money = (v: number) => maskMoneyText(hidden, fmt(v));
  const dark = useIsDarkMode();
  const accent = dark ? "#818cf8" : spendingChartTheme(false).accent;

  const now = new Date();
  const curY = now.getFullYear();
  const curM = now.getMonth() + 1;
  const [ym, setYm] = useState({ y: curY, m: curM });
  const [openDay, setOpenDay] = useState<number | null>(null);
  const [view, setView] = useState<"month" | "year">("month");
  const [year, setYear] = useState(curY);
  const atCurrent = ym.y === curY && ym.m === curM;
  const daysInMonth = new Date(ym.y, ym.m, 0).getDate();

  const step = (delta: number) => {
    if (delta > 0 && atCurrent) return;
    const d = new Date(ym.y, ym.m - 1 + delta, 1);
    setYm({ y: d.getFullYear(), m: d.getMonth() + 1 });
    setOpenDay(null);
  };

  // Jump to a month with one day open (year-view click, top-day click).
  const goTo = (y: number, m: number, d: number) => {
    setYm({ y, m });
    setOpenDay(d);
    setView("month");
  };

  const { data: raw, isLoading, isError } = useQuery<any[]>({
    queryKey: ["spending-daily", iso(ym.y, ym.m, 1), accountId, cardId, variableOnly, "purchase"],
    queryFn: () => spendingApi.daily(iso(ym.y, ym.m, 1), iso(ym.y, ym.m, daysInMonth), accountId, cardId, variableOnly, true),
  });

  // The month total is the backend's own figure (same call as the Monthly bar
  // and the pace line), so all three agree for the same filters.
  const monthStart = iso(ym.y, ym.m, 1);
  const { data: monthlyRows, isLoading: totalLoading, isError: totalError } = useQuery<any[]>({
    queryKey: ["spending-monthly", monthStart, monthEndForQuery(ym.y, ym.m, now), accountId, cardId, variableOnly],
    queryFn: () => spendingApi.monthly(monthStart, monthEndForQuery(ym.y, ym.m, now), accountId, cardId, variableOnly),
  });

  const stats = useMemo(() => {
    const byDay = new Map<number, { total: number; count: number }>();
    let max = 0;
    for (const r of raw ?? []) {
      const v = parseFloat(r.total);
      const day = parseInt(String(r.date).slice(8, 10), 10);
      byDay.set(day, { total: v, count: Number(r.count ?? 0) });
      if (v > max) max = v;
    }
    const total = monthTotalFor(monthlyRows, `${ym.y}-${String(ym.m).padStart(2, "0")}`);
    const avg = dailyAverage(total, daysElapsedInMonth(ym.y, ym.m, new Date()));
    return { byDay, total, max, avg };
  }, [raw, monthlyRows, ym]);

  const dayIso = openDay ? iso(ym.y, ym.m, openDay) : null;
  const { data: lines = [], isLoading: linesLoading } = useQuery<any[]>({
    queryKey: ["spending-daily-lines", dayIso, accountId, cardId, variableOnly, "purchase"],
    queryFn: () => spendingApi.lineItems(dayIso!, dayIso!, accountId, cardId, 50, variableOnly, true),
    enabled: !!dayIso,
  });

  const cells = calendarGrid(ym.y, ym.m);

  const switcher = (
    <div role="group" aria-label="Calendar view" className="inline-flex rounded-md border border-gray-200 dark:border-gray-700 overflow-hidden text-sm">
      {(["month", "year"] as const).map((v) => (
        <button
          key={v}
          type="button"
          aria-pressed={view === v}
          onClick={() => { if (v === "year") setYear(ym.y); setView(v); }}
          className={`px-3 py-1.5 max-lg:min-h-[44px] capitalize ${view === v ? "bg-indigo-600 text-white" : "text-gray-700 dark:text-[#c4ccd8] hover:bg-gray-50 dark:hover:bg-[#2a2f3d]"}`}
        >
          {v}
        </button>
      ))}
    </div>
  );

  const patterns = (
    <DailyPatterns
      accountId={accountId}
      cardId={cardId}
      variableOnly={variableOnly}
      onPickDate={(d) => goTo(parseInt(d.slice(0, 4), 10), parseInt(d.slice(5, 7), 10), parseInt(d.slice(8, 10), 10))}
    />
  );

  if (view === "year") {
    return (
      <div className="space-y-4" data-testid="daily-tab">
        <div className="card">
          <div className="flex items-center justify-between gap-3 mb-3 flex-wrap">
            <div className="flex items-center gap-1">
              <button onClick={() => setYear(year - 1)} aria-label="Previous year" className="btn-ghost p-2 max-lg:min-h-[44px]">
                <ChevronLeft size={18} />
              </button>
              <h3 className="font-semibold text-gray-900 dark:text-[#c4ccd8] min-w-[4rem] text-center">{year}</h3>
              <button onClick={() => setYear(year + 1)} disabled={year >= curY} aria-label="Next year"
                className="btn-ghost p-2 max-lg:min-h-[44px] disabled:opacity-30">
                <ChevronRight size={18} />
              </button>
            </div>
            {switcher}
          </div>
          <p className="text-xs text-gray-600 dark:text-[#b4bcc8] mb-2" data-testid="purchase-date-caption">Days are by purchase date, so a charge that posted later counts on the day it was made.</p>
          <YearCalendar year={year} accent={accent} accountId={accountId} cardId={cardId} variableOnly={variableOnly}
            onPick={(m, d) => goTo(year, m, d)} />
        </div>
        {patterns}
      </div>
    );
  }

  return (
    <div className="space-y-4" data-testid="daily-tab">
      <div className="card">
        <div className="flex items-center justify-between gap-3 mb-3 flex-wrap">
          <div className="flex items-center gap-1">
            <button onClick={() => step(-1)} aria-label="Previous month" className="btn-ghost p-2 max-lg:min-h-[44px]">
              <ChevronLeft size={18} />
            </button>
            <h3 className="font-semibold text-gray-900 dark:text-[#c4ccd8] min-w-[8.5rem] text-center">
              {MONTHS[ym.m - 1]} {ym.y}
            </h3>
            <button onClick={() => step(1)} disabled={atCurrent} aria-label="Next month"
              className="btn-ghost p-2 max-lg:min-h-[44px] disabled:opacity-30">
              <ChevronRight size={18} />
            </button>
          </div>
          <div className="flex items-center gap-3 flex-wrap justify-end">
          {switcher}
          <div className="text-right text-sm">
            {/* Never $0 for "not loaded": the backend total may still be in flight or failed. */}
            {totalError ? (
              <div className="text-xs text-gray-600 dark:text-[#b4bcc8]">Couldn't load total</div>
            ) : (
              <>
                <div className="font-semibold tabular-nums text-gray-900 dark:text-[#c4ccd8]">{totalLoading ? "—" : money(stats.total)}</div>
                <div className="text-xs text-gray-600 dark:text-[#b4bcc8] tabular-nums">{totalLoading ? "—" : money(stats.avg)} / day{variableOnly ? " · variable only" : ""}</div>
                <div className="text-xs text-gray-600 dark:text-[#b4bcc8]" data-testid="total-basis-caption">Total uses posting dates</div>
              </>
            )}
          </div>
          </div>
        </div>

        {isLoading && <p className="py-6 text-center text-sm text-gray-400">Loading…</p>}
        {isError && <p className="py-6 text-center text-sm text-gray-400">Couldn't load daily spending.</p>}

        <p className="text-xs text-gray-600 dark:text-[#b4bcc8] mb-2" data-testid="purchase-date-caption">Days are by purchase date, so a charge that posted later counts on the day it was made.</p>

        {raw && (
          <div className="grid grid-cols-7 gap-1 max-w-xl mx-auto">
            {WEEKDAYS.map((w, i) => (
              <div key={i} className="text-center text-xs uppercase tracking-wide text-gray-600 dark:text-[#b4bcc8] pb-1">{w}</div>
            ))}
            {cells.map((day, i) => {
              if (day === null) return <div key={i} />;
              const total = stats.byDay.get(day)?.total ?? 0;
              const s = shade(total, stats.max);
              const isFuture = atCurrent && day > now.getDate();
              const label = `${MONTHS[ym.m - 1]} ${day}: ${money(total)}`;
              const selected = openDay === day;
              const pct = Math.round(s * 70);
              return (
                <button
                  key={i}
                  type="button"
                  title={label}
                  aria-label={label}
                  aria-pressed={selected}
                  disabled={isFuture}
                  onClick={() => setOpenDay(selected ? null : day)}
                  style={total > 0 ? { background: `color-mix(in srgb, ${accent} ${pct}%, transparent)`, color: dayCellTextColor(accent, s, dark) } : undefined}
                  className={`aspect-square min-w-0 rounded-md border flex flex-col items-center justify-center text-xs leading-tight
                    ${selected ? "border-indigo-500 ring-1 ring-indigo-500" : "border-gray-200 dark:border-gray-700"}
                    ${isFuture ? "opacity-30" : ""}
                    ${total > 0 ? "" : "text-gray-800 dark:text-gray-100"}`}
                >
                  <span className="font-medium">{day}</span>
                  {total > 0 && <span className="hidden sm:block text-xs tabular-nums">{money(total)}</span>}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {openDay !== null && (
        <div className="card" data-testid="daily-lines">
          <h4 className="text-xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2">
            {MONTHS[ym.m - 1]} {openDay}
            {" · "}
            <span className="tabular-nums">{money(stats.byDay.get(openDay)?.total ?? 0)}</span>
            {(stats.byDay.get(openDay)?.count ?? 0) > 0 && ` · ${stats.byDay.get(openDay)!.count} ${stats.byDay.get(openDay)!.count === 1 ? "charge" : "charges"}`}
          </h4>
          {linesLoading && <p className="text-sm text-gray-400">Loading…</p>}
          {!linesLoading && lines.length === 0 && <p className="text-sm text-gray-400">No spending on this day.</p>}
          <div className="space-y-1.5">
            {lines.map((x: any, i: number) => (
              <div key={i} className="flex items-baseline justify-between gap-3 text-sm">
                <span className="truncate text-gray-700 dark:text-gray-300" title={x.description}>
                  <span className="text-gray-400 mr-1.5 text-xs tabular-nums">
                    {new Date(x.date + "T12:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric" })}
                  </span>
                  {x.description}
                  <span className="ml-1.5 text-[10px] uppercase tracking-wide text-gray-400">{x.source === "card" ? "card" : "checking"}</span>
                </span>
                <span className="shrink-0 tabular-nums font-medium text-red-600 dark:text-red-400">{money(Math.abs(Number(x.amount)))}</span>
              </div>
            ))}
          </div>
        </div>
      )}
      {patterns}
    </div>
  );
}
