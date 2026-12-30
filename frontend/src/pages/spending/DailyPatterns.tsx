import { useQuery } from "@tanstack/react-query";
import { spendingApi } from "../../api";
import { fmt } from "../../lib/utils";
import { maskMoneyText } from "../../lib/maskMoney";
import { useBalancesHidden } from "../../store/balanceVisibility";
import { useIsDarkMode } from "../../store/theme";
import { spendingChartTheme } from "../../lib/spendingChartTheme";
import { lightestPart, noSpendLine, patternHeadline, quietHeadline } from "../../lib/calendarGrid";

interface Props {
  accountId?: number;
  cardId?: number;
  variableOnly: boolean;
  /** Jump the calendar to this "YYYY-MM-DD". */
  onPickDate: (date: string) => void;
}

const ordinal = (n: number) => {
  const v = n % 100;
  const s = ["th", "st", "nd", "rd"];
  return `${n}${s[(v - 20) % 10] ?? s[v] ?? s[0]}`;
};

function Bars({ rows, color }: { rows: { key: string; label: string; share: number; big: number; extra?: string }[]; color: string }) {
  return (
    <div className="space-y-1.5">
      {rows.map((r) => (
        <div key={r.key} className="flex items-center gap-2 text-xs">
          <span className="w-14 shrink-0 text-gray-700 dark:text-[#c4ccd8]">{r.label}</span>
          <div className="flex-1 min-w-0 h-3 rounded bg-gray-100 dark:bg-[#2a2f3d] overflow-hidden">
            <div className="h-full rounded" style={{ width: `${Math.round(r.share * 100)}%`, background: color }} />
          </div>
          <span className="min-w-[6rem] whitespace-nowrap shrink-0 text-right tabular-nums text-gray-700 dark:text-[#c4ccd8]">
            {Math.round(r.share * 100)}% · {r.big}{r.extra ? ` · ${r.extra}` : ""}
          </span>
        </div>
      ))}
    </div>
  );
}

/** Big-spend patterns over the last 12 months (top 10% of spend days). Context only. */
export default function DailyPatterns({ accountId, cardId, variableOnly, onPickDate }: Props) {
  const hidden = useBalancesHidden();
  const money = (v: number) => maskMoneyText(hidden, fmt(v));
  const t = spendingChartTheme(useIsDarkMode());

  const { data, isLoading, isError } = useQuery<any>({
    queryKey: ["spending-daily-patterns", accountId, cardId, variableOnly],
    queryFn: () => spendingApi.dailyPatterns(accountId, cardId, variableOnly),
  });

  const quiet = data?.enough_history ? quietHeadline(data.weekdays, data.quiet_weekdays ?? [], money) : null;
  const light = data?.enough_history ? lightestPart(data.month_parts) : null;

  return (
    <div className="card space-y-4" data-testid="daily-patterns">
      <h3 className="font-semibold text-gray-900 dark:text-[#c4ccd8]">When you spend big</h3>
      {isLoading && <p className="text-sm text-gray-400">Loading…</p>}
      {isError && <p className="text-sm text-gray-400">Couldn't load spending patterns.</p>}
      {data && !data.enough_history && (
        <p className="text-sm text-gray-600 dark:text-[#b4bcc8]">Not enough history yet. Patterns appear once there are 20 days with spending in the last 12 months.</p>
      )}
      {data?.enough_history && (
        <>
          <p className="text-sm font-medium text-gray-900 dark:text-[#e5e9f0]">
            {patternHeadline(data.weekdays) ?? "No big-spend days in the last 12 months."}
          </p>
          <p className="text-xs text-gray-600 dark:text-[#b4bcc8]">
            Big-spend days are your top 10% of spending days over the last 12 months
            {data.threshold != null && <> (about {money(parseFloat(data.threshold))} or more)</>}.
          </p>

          <section>
            <h4 className="text-xs uppercase tracking-wide text-gray-600 dark:text-[#b4bcc8] mb-2">By weekday · share · big days · avg day</h4>
            <Bars
              color={t.curFill}
              rows={data.weekdays.map((w: any) => ({
                key: String(w.weekday), label: String(w.name).slice(0, 3), share: w.share, big: w.big_days,
                extra: money(parseFloat(w.avg_spend)),
              }))}
            />
          </section>

          <section>
            <h4 className="text-xs uppercase tracking-wide text-gray-600 dark:text-[#b4bcc8] mb-2">By time of month</h4>
            <Bars
              color={t.curFill}
              rows={data.month_parts.map((p: any) => ({ key: p.label, label: p.label, share: p.share, big: p.big_days }))}
            />
            {data.top_dates_of_month.length > 0 && (
              <p className="text-xs text-gray-600 dark:text-[#b4bcc8] mt-2">
                Most common dates: {data.top_dates_of_month.map(ordinal).join(", ")}
              </p>
            )}
          </section>

          <section>
            <h4 className="text-xs uppercase tracking-wide text-gray-600 dark:text-[#b4bcc8] mb-2">Biggest days</h4>
            <div className="space-y-1">
              {data.top_days.map((d: any) => (
                <button
                  key={d.date}
                  type="button"
                  onClick={() => onPickDate(String(d.date).slice(0, 10))}
                  className="w-full flex items-baseline justify-between gap-3 text-sm rounded px-1 py-1 max-lg:min-h-[44px] hover:bg-gray-50 dark:hover:bg-[#2a2f3d] text-left"
                >
                  <span className="text-gray-700 dark:text-gray-300">
                    {new Date(String(d.date).slice(0, 10) + "T12:00:00").toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", year: "numeric" })}
                    <span className="ml-1.5 text-xs text-gray-500 dark:text-[#b4bcc8]">{d.count} {d.count === 1 ? "charge" : "charges"}</span>
                  </span>
                  <span className="shrink-0 tabular-nums font-medium text-gray-900 dark:text-[#e5e9f0]">{money(parseFloat(d.total))}</span>
                </button>
              ))}
            </div>
          </section>

          <section data-testid="quiet-days" className="space-y-1.5 border-t border-gray-200 dark:border-gray-700 pt-4">
            <h3 className="font-semibold text-gray-900 dark:text-[#c4ccd8]">When you spend less</h3>
            {quiet && <p className="text-sm font-medium text-gray-900 dark:text-[#e5e9f0]">{quiet}</p>}
            {light && (
              <p className="text-xs text-gray-600 dark:text-[#b4bcc8]">
                Lightest stretch of the month: days {light.label} — about {money(light.avg)} a day.
              </p>
            )}
            <p className="text-xs text-gray-600 dark:text-[#b4bcc8]">{noSpendLine(data.no_spend_days ?? 0)}</p>
            <p className="text-xs text-gray-600 dark:text-[#b4bcc8]">Counted by purchase date.</p>
          </section>
        </>
      )}
    </div>
  );
}
