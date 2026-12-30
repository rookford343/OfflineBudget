"""Spending-tab insights: a per-day total and "what changed this month".

Context only. Both read the same spend rows every Spending chart reads
(services/spending_variable.spend_rows), so they agree with the bars and
drill-downs. Nothing here feeds the forecast, Safety Margin, Left to Spend,
budgets, digests or emails.
"""
from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from backend import models
from backend.services.merchant_normalizer import build_alias_map, display_name
from backend.services.spending_variable import effective_day, spend_rows_by_effective_day, spend_rows

ZERO = Decimal("0")
HOT_MIN_DOLLARS = Decimal("25")
HOT_MIN_PCT = 0.20
HISTORY_MONTHS = 6
MIN_HISTORY_MONTHS = 3
NEW_MERCHANT_LOOKBACK_MONTHS = 12
MAX_HOT, MAX_COOLING, MAX_NEW_MERCHANTS = 2, 1, 3


@dataclass
class CategoryMove:
    category_id: int
    category_name: str
    color: str | None
    actual: Decimal
    average: Decimal
    delta: Decimal
    pct: float


@dataclass
class MonthInsights:
    hot: list[CategoryMove]
    cooling: list[CategoryMove]
    new_merchants: list[tuple[str, Decimal, int]]  # (name, total, charge count)
    largest: object | None  # a ClassifiedRow


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def daily_totals(
    db: Session, user_id: int, start: date, end: date, *, by_purchase_date: bool = False, **filters,
) -> list[tuple[date, Decimal, int]]:
    """[(day, net total, charge count)] for every day in [start, end], zero
    filled. Refunds net against the day's total; `count` counts charges only.
    Days are posting dates unless `by_purchase_date`, which uses purchase days
    (`effective_day`)."""
    totals: defaultdict[date, Decimal] = defaultdict(Decimal)
    counts: defaultdict[date, int] = defaultdict(int)
    rows = (spend_rows_by_effective_day if by_purchase_date else spend_rows)(db, user_id, start, end, **filters)
    for r in rows:
        day = effective_day(r.row) if by_purchase_date else r.row.date
        totals[day] += r.verdict.amount
        if r.verdict.amount > 0:
            counts[day] += 1
    days = (end - start).days + 1
    return [
        (d, totals.get(d, ZERO), counts.get(d, 0))
        for d in (start + timedelta(days=i) for i in range(days))
    ]


PATTERN_WINDOW_DAYS = 365
PATTERN_MIN_SPEND_DAYS = 20
BIG_DAY_PERCENTILE = 90
WEEKDAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
MONTH_PARTS = [("1–7", 1, 7), ("8–14", 8, 14), ("15–21", 15, 21), ("22–end", 22, 31)]


@dataclass
class DailyPatterns:
    enough_history: bool
    window_start: date
    window_end: date
    threshold: Decimal | None = None
    big_day_count: int = 0
    weekdays: list[dict] | None = None
    month_parts: list[dict] | None = None
    top_dates_of_month: list[int] | None = None
    top_days: list[tuple[date, Decimal, int]] | None = None
    no_spend_days: int = 0
    quiet_weekdays: list[int] | None = None


def daily_patterns(db: Session, user_id: int, today: date, **filters) -> DailyPatterns:
    """When Dan's big-spend days fall. A big day totals at least the 90th
    percentile (nearest rank) of the window's positive daily totals, so ties at
    the threshold all count and refund-only days never do. Calendar dates only
    (no timezone shift). Fewer than PATTERN_MIN_SPEND_DAYS spend days -> not
    enough history, every list empty."""
    start = today - timedelta(days=PATTERN_WINDOW_DAYS)
    days = daily_totals(db, user_id, start, today, by_purchase_date=True, **filters)
    spend = [(d, t, c) for d, t, c in days if t > 0]
    if len(spend) < PATTERN_MIN_SPEND_DAYS:
        return DailyPatterns(False, start, today, None, 0, [], [], [], [], 0, [])

    ordered = sorted(t for _, t, _ in spend)
    rank = -(-len(ordered) * BIG_DAY_PERCENTILE // 100)  # ceil, integer math
    threshold = ordered[rank - 1]
    big = [(d, t, c) for d, t, c in spend if t >= threshold]
    n_big = len(big)

    def sun_first(d: date) -> int:
        return (d.weekday() + 1) % 7

    totals_by_wd = [ZERO] * 7
    days_by_wd = [0] * 7
    for d, t, _ in days:
        totals_by_wd[sun_first(d)] += t
        days_by_wd[sun_first(d)] += 1
    big_by_wd = [0] * 7
    for d, _, _ in big:
        big_by_wd[sun_first(d)] += 1
    weekdays = [
        {"weekday": i, "name": WEEKDAY_NAMES[i], "big_days": big_by_wd[i],
         "share": big_by_wd[i] / n_big,
         "avg_spend": (totals_by_wd[i] / days_by_wd[i]).quantize(Decimal("0.01")) if days_by_wd[i] else ZERO}
        for i in range(7)
    ]

    month_parts = []
    for label, lo, hi in MONTH_PARTS:
        count = sum(1 for d, _, _ in big if lo <= d.day <= hi)
        in_part = [t for d, t, _ in days if lo <= d.day <= hi]
        avg = (sum(in_part, ZERO) / len(in_part)).quantize(Decimal("0.01")) if in_part else ZERO
        month_parts.append({"label": label, "big_days": count, "share": count / n_big, "avg_spend": avg})

    no_spend_days = sum(1 for _, t, _ in days if t <= 0)
    quiet_weekdays = [w["weekday"] for w in sorted(weekdays, key=lambda w: (w["avg_spend"], w["weekday"]))[:2]]

    by_dom: dict[int, list] = {}
    for d, t, _ in big:
        agg = by_dom.setdefault(d.day, [0, ZERO])
        agg[0] += 1
        agg[1] += t
    top_dates = sorted(by_dom, key=lambda k: (-by_dom[k][0], -by_dom[k][1], k))[:3]

    top_days = sorted(spend, key=lambda x: (-x[1], x[0]))[:5]
    return DailyPatterns(True, start, today, threshold, n_big, weekdays, month_parts, top_dates, top_days,
                         no_spend_days, quiet_weekdays)


def _category_month_totals(rows) -> dict[int, dict[tuple[int, int], Decimal]]:
    out: dict[int, dict[tuple[int, int], Decimal]] = {}
    for r in rows:
        if r.category_id is None:
            continue
        key = (r.row.date.year, r.row.date.month)
        bucket = out.setdefault(r.category_id, defaultdict(Decimal))
        bucket[key] += r.verdict.amount
    return out


def pace_average(
    months: dict[tuple[int, int], Decimal], year: int, month: int, today: date,
) -> Decimal | None:
    """The "usual" figure for one series in (year, month): its monthly totals
    over the full months before it (callers pass up to HISTORY_MONTHS of them),
    averaged across the months since its first spend, prorated by day of month
    when the month is still in progress. None under MIN_HISTORY_MONTHS months of
    history or a non-positive average. The one rule What changed and the
    History pill share."""
    if not months:
        return None
    earliest = min(months)
    span = (year * 12 + month) - (earliest[0] * 12 + earliest[1])
    if span < MIN_HISTORY_MONTHS:
        return None
    in_progress = (today.year, today.month) == (year, month)
    fraction = Decimal(today.day) / Decimal(calendar.monthrange(year, month)[1]) if in_progress else Decimal(1)
    average = sum(months.values(), ZERO) / span * fraction
    return average if average > 0 else None


def _prior_months_range(year: int, month: int) -> tuple[date, date]:
    first = _shift_month(year, month, -HISTORY_MONTHS)
    return date(first[0], first[1], 1), _month_bounds(*_shift_month(year, month, -1))[1]


def _category_moves(
    db: Session, user_id: int, year: int, month: int, today: date, month_rows, **filters,
) -> tuple[list[CategoryMove], list[CategoryMove]]:
    history_start, prior_end = _prior_months_range(year, month)
    history = _category_month_totals(spend_rows(db, user_id, history_start, prior_end, **filters))
    current = _category_month_totals(month_rows).copy()

    names = {
        c.id: c for c in db.query(models.Category).filter(models.Category.user_id == user_id)
    }
    moves: list[CategoryMove] = []
    for category_id, months in history.items():
        category = names.get(category_id)
        if category is None:
            continue
        average = pace_average(months, year, month, today)
        if average is None:
            continue
        actual = current.get(category_id, {}).get((year, month), ZERO)
        delta = actual - average
        moves.append(CategoryMove(
            category_id=category_id, category_name=category.name, color=category.color,
            actual=actual, average=average, delta=delta, pct=float(delta / average),
        ))
    hot = sorted(
        (m for m in moves if m.delta >= HOT_MIN_DOLLARS and m.pct >= HOT_MIN_PCT),
        key=lambda m: m.delta, reverse=True,
    )[:MAX_HOT]
    cooling = sorted(
        (m for m in moves if m.delta <= -HOT_MIN_DOLLARS and m.pct <= -HOT_MIN_PCT),
        key=lambda m: m.delta,
    )[:MAX_COOLING]
    return hot, cooling


def _merchant_key(r, alias_map) -> str:
    raw = r.row.description if r.source == "checking" else r.row.merchant
    return display_name(raw, alias_map)


def _new_merchants(db, user_id, year, month, month_rows, **filters) -> list[tuple[str, Decimal, int]]:
    alias_map = build_alias_map(db, user_id)
    first = _shift_month(year, month, -NEW_MERCHANT_LOOKBACK_MONTHS)
    month_start = date(year, month, 1)
    seen_before = {
        _merchant_key(r, alias_map)
        for r in spend_rows(db, user_id, date(first[0], first[1], 1), month_start - timedelta(days=1), **filters)
        if r.verdict.amount > 0
    }
    totals: defaultdict[str, Decimal] = defaultdict(Decimal)
    counts: defaultdict[str, int] = defaultdict(int)
    for r in month_rows:
        key = _merchant_key(r, alias_map)
        totals[key] += r.verdict.amount
        if r.verdict.amount > 0:
            counts[key] += 1
    fresh = [
        (name, totals[name], count) for name, count in counts.items()
        if name not in seen_before and totals[name] > 0
    ]
    fresh.sort(key=lambda t: t[1], reverse=True)
    return fresh[:MAX_NEW_MERCHANTS]


def month_insights(
    db: Session, user_id: int, year: int, month: int, today: date, **filters,
) -> MonthInsights:
    """What changed in a month: categories running hot or cooling off against
    their average of the prior full months, merchants seen for the first time
    in a year, and the single largest charge. `filters` (account_id, card_id,
    variable_only) apply to every read so the pieces agree with each other."""
    start, end = _month_bounds(year, month)
    month_rows = spend_rows(db, user_id, start, end, **filters)
    hot, cooling = _category_moves(db, user_id, year, month, today, month_rows, **filters)
    charges = [r for r in month_rows if r.verdict.amount > 0]
    largest = max(charges, key=lambda r: r.verdict.amount, default=None)
    return MonthInsights(
        hot=hot, cooling=cooling,
        new_merchants=_new_merchants(db, user_id, year, month, month_rows, **filters),
        largest=largest,
    )


@dataclass
class History:
    months: list[tuple[str, Decimal]]  # (YYYY-MM, net total), oldest first, zero filled
    average: Decimal | None  # full months only; None when there are none
    pace_average: Decimal | None = None  # What changed's basis (see pace_average)
    top: list[tuple[str, Decimal, int]] | None = None
    recent: list | None = None  # ClassifiedRows, newest first


MIN_HISTORY_WINDOW, MAX_HISTORY_WINDOW = 1, 24
TOP_MERCHANTS, RECENT_CHARGES = 5, 10


def clamp_months(months: int) -> int:
    return max(MIN_HISTORY_WINDOW, min(MAX_HISTORY_WINDOW, months))


def _window(months: int, today: date) -> tuple[date, date]:
    first = _shift_month(today.year, today.month, -(months - 1))
    return date(first[0], first[1], 1), _month_bounds(today.year, today.month)[1]


def _month_series(rows, months: int, today: date) -> tuple[list[tuple[str, Decimal]], Decimal | None]:
    totals: defaultdict[tuple[int, int], Decimal] = defaultdict(Decimal)
    for r in rows:
        totals[(r.row.date.year, r.row.date.month)] += r.verdict.amount
    keys = [_shift_month(today.year, today.month, -i) for i in range(months - 1, -1, -1)]
    series = [(f"{y:04d}-{m:02d}", totals.get((y, m), ZERO)) for y, m in keys]
    full = [total for _, total in series[:-1]]  # the current month is still in progress
    return series, (sum(full, ZERO) / len(full) if full else None)


def _pace_for(db: Session, user_id: int, today: date, keep, **filters) -> Decimal | None:
    """pace_average for the current month over the rows `keep` selects, read
    from the same prior-months window What changed reads."""
    start, end = _prior_months_range(today.year, today.month)
    totals: defaultdict[tuple[int, int], Decimal] = defaultdict(Decimal)
    for r in spend_rows(db, user_id, start, end, **filters):
        if keep(r):
            totals[(r.row.date.year, r.row.date.month)] += r.verdict.amount
    return pace_average(dict(totals), today.year, today.month, today)


def category_history(
    db: Session, user_id: int, category_ids: list[int], months: int, today: date, **filters,
) -> History:
    """Monthly net spend for a category set (a parent plus its children), the
    average of its full months, and its top merchants over the window."""
    from backend.services.spending_helpers import merchant_totals

    months = clamp_months(months)
    start, end = _window(months, today)
    wanted = set(category_ids)
    rows = [r for r in spend_rows(db, user_id, start, end, **filters) if r.category_id in wanted]
    series, average = _month_series(rows, months, today)
    pace = _pace_for(db, user_id, today, lambda r: r.category_id in wanted, **filters)
    top = merchant_totals(db, user_id, start, end, category_ids=category_ids, limit=TOP_MERCHANTS, **filters)
    return History(months=series, average=average, pace_average=pace, top=top)


def merchant_history(
    db: Session, user_id: int, name: str, months: int, today: date, **filters,
) -> History:
    """Monthly net spend for one merchant (matched on its display name), the
    average of its full months, and its last charges."""
    months = clamp_months(months)
    start, end = _window(months, today)
    alias_map = build_alias_map(db, user_id)
    rows = [r for r in spend_rows(db, user_id, start, end, **filters) if _merchant_key(r, alias_map) == name]
    series, average = _month_series(rows, months, today)
    pace = _pace_for(db, user_id, today, lambda r: _merchant_key(r, alias_map) == name, **filters)
    charges = sorted((r for r in rows if r.verdict.amount > 0), key=lambda r: r.row.date, reverse=True)
    return History(months=series, average=average, pace_average=pace, recent=charges[:RECENT_CHARGES])
