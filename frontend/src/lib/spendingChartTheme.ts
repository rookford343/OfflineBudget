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

const CARD_BG = { light: "#ffffff", dark: "#131c2e" }; // --c-card in index.css

function rgb(hex: string): [number, number, number] {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function luminance([r, g, b]: [number, number, number]): number {
  const f = (c: number) => { const v = c / 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}

function contrast(a: [number, number, number], b: [number, number, number]): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

/**
 * Text color for a calendar day cell filled with `accent` at `shade` (0..1, scaled to
 * the cells' 70% max mix) over the theme's card background: whichever of the theme
 * module's light/dark text colors has the higher WCAG contrast against the blended fill.
 */
export function dayCellTextColor(accent: string, shade: number, dark: boolean): string {
  const alpha = Math.round(Math.min(1, Math.max(0, shade)) * 70) / 100;
  const bg = rgb(dark ? CARD_BG.dark : CARD_BG.light);
  const fg = rgb(accent);
  const fill = [0, 1, 2].map((i) => Math.round(fg[i]! * alpha + bg[i]! * (1 - alpha))) as [number, number, number];
  const darkText = spendingChartTheme(false).text;
  const lightText = spendingChartTheme(true).text;
  return contrast(rgb(darkText), fill) >= contrast(rgb(lightText), fill) ? darkText : lightText;
}
