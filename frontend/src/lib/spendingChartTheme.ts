const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

/** "2026-07" -> "July 2026"; anything malformed comes back unchanged. */
export function monthLabel(ym: string): string {
  const m = /^(\d{4})-(\d{2})/.exec(ym);
  const name = m ? MONTHS[Number(m[2]) - 1] : undefined;
  return m && name ? `${name} ${m[1]}` : ym;
}

/** Shared palette for the Spending panels; pair with useIsDarkMode() so it follows the toggle. */
export function spendingChartTheme(dark: boolean) {
  return {
    grid: dark ? "#3a4051" : "#e5e7eb",
    tick: dark ? "#b4bcc8" : "#4b5563",
    tickSize: 12,
    text: dark ? "#e5e9f0" : "#111827",
    avgLabel: dark ? "#c4ccd8" : "#374151",
    avgStroke: dark ? "#c4ccd8" : "#4b5563",
    barFill: dark ? "#4b5675" : "#c7d2fe",
    curFill: dark ? "#a5b4fc" : "#6366f1",
    accent: dark ? "#a5b4fc" : "#6366f1",
    cursor: dark ? "#2a2f3d" : "#f3f4f6",
    tooltipBg: dark ? "#2a2f3d" : "#ffffff",
  };
}
