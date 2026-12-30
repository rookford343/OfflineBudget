import calendar
from datetime import date
from decimal import Decimal
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_
from sqlalchemy.orm import Session
from backend import models
from backend import schemas
from backend.dependencies import get_db, get_current_user
from backend.services.spending_helpers import merchant_totals
from backend.services.real_spend import ClassifiedRow, classified_rows
from backend.services.spending_variable import effective_day, spend_rows, spend_rows_by_effective_day
from backend.services.spending_insights import category_history, daily_patterns, daily_totals, merchant_history, month_insights
from backend.services.summary_generator import generate_monthly_digest, generate_weekly_digest
from backend.services.budget_snapshot import compute_budget_snapshot
from backend.services.recent_activity import get_recent_activity
from backend.services.spending_figures import direct_actual, discretionary_left, mean_total, merge_breakdowns, monthly_averages

# Bands on the stacked monthly chart before the tail collapses into the
# synthetic "Everything else" band.
_MAX_STACK_CATEGORIES = 12
# Sentinel for the synthetic "Everything else" band; negative so it can never
# collide with a real category id.
_OTHER_CATEGORY_ID = -1
# Never "Other": users have a real top-level category with that name.
_OTHER_CATEGORY_NAME = "Everything else"
# Sankey node id of the synthetic band; real categories use "expense:<name>",
# so a real category literally named "Everything else" stays a separate node.
_OTHER_SANKEY_ID = "expense:__everything_else__"


def _budgeted_category_ids(db: Session, user_id: int) -> set[int]:
    """Categories the app treats as budgeted; never collapsed: a positive
    budget allocation (any year/month), an active recurring expense item
    (the Committed part), and every child of a budgeted category."""
    ids = {
        cid for (cid,) in db.query(models.BudgetAllocation.category_id).filter(
            models.BudgetAllocation.user_id == user_id,
            models.BudgetAllocation.budgeted_amount > 0,
        ).distinct()
    }
    today = date.today()
    ids |= {
        cid for (cid,) in db.query(models.RecurringItem.category_id).filter(
            models.RecurringItem.user_id == user_id,
            models.RecurringItem.is_active.is_(True),
            models.RecurringItem.type == models.RecurringType.expense,
            models.RecurringItem.category_id.isnot(None),
            or_(models.RecurringItem.end_date.is_(None), models.RecurringItem.end_date >= today),
        ).distinct()
    }
    for cid, parent_id in db.query(models.Category.id, models.Category.parent_id).filter(
        models.Category.user_id == user_id, models.Category.parent_id.isnot(None),
    ):
        if parent_id in ids:
            ids.add(cid)
    return ids


def _named_keys(ranked: list, budgeted: set) -> set:
    """Budgeted categories are always named (even past the cap); the largest
    unbudgeted ones fill the remaining slots up to _MAX_STACK_CATEGORIES.
    `ranked` is (key, total) sorted by total descending."""
    named = {k for k, _ in ranked if k in budgeted}
    for k, _ in ranked:
        if len(named) >= _MAX_STACK_CATEGORIES:
            break
        named.add(k)
    return named

router = APIRouter(prefix="/spending", tags=["spending"])


def _spend_rows(db: Session, user_id: int, start: date, end: date, **filters) -> list[ClassifiedRow]:
    """Thin alias of services.spending_variable.spend_rows (one definition of
    the spend-row logic); accepts `variable_only` through **filters."""
    return spend_rows(db, user_id, start, end, **filters)


@router.get("/monthly", response_model=list[schemas.MonthlySpendingEntry])
def spending_monthly(
    start: date = Query(...),
    end: date = Query(...),
    account_id: Optional[int] = None,
    card_id: Optional[int] = None,
    variable_only: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    results: dict[str, dict] = {}
    for r in _spend_rows(db, user.id, start, end, account_id=account_id, card_id=card_id, variable_only=variable_only):
        month = r.row.date.strftime("%Y-%m")
        bucket = results.setdefault(month, {"checking": Decimal("0"), "cards": Decimal("0")})
        bucket["checking" if r.source == "checking" else "cards"] += r.verdict.amount

    entries = [
        schemas.MonthlySpendingEntry(
            month=month,
            total=data["checking"] + data["cards"],
            checking=data["checking"],
            cards=data["cards"],
        )
        for month, data in sorted(results.items())
    ]
    average = mean_total([e.total for e in entries])
    for e in entries:
        e.monthly_average = average
    return entries


@router.get("/transactions", response_model=list[schemas.SpendingLineItem])
def spending_line_items(
    start: date = Query(...),
    end: date = Query(...),
    account_id: Optional[int] = None,
    card_id: Optional[int] = None,
    limit: int = 25,
    variable_only: bool = False,
    by_purchase_date: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """The rows behind a spending total, largest first.

    Filters are kept identical to /monthly on purpose: the drill-down exists to
    explain a bar, so anything excluded from the bar (internal transfers, card
    payoffs) must be excluded here too. Reading the raw transaction list
    instead put "Transfer to Savings" at the top of a panel captioned
    "transfers excluded" -- consistent numbers depend on one shared predicate,
    not two similar ones.
    """
    items: list[schemas.SpendingLineItem] = []
    if by_purchase_date:
        # The Daily view's day list: rows counted and dated by purchase day.
        rows = spend_rows_by_effective_day(
            db, user.id, start, end, account_id=account_id, card_id=card_id, variable_only=variable_only)
        items = [_line_item(r, effective_day(r.row)) for r in rows]
    else:
        for r in _spend_rows(db, user.id, start, end, account_id=account_id, card_id=card_id, variable_only=variable_only):
            items.append(_line_item(r))

    items.sort(key=lambda i: i.amount, reverse=True)
    return items[:limit]


def _today() -> date:
    return date.today()


def _line_item(r: ClassifiedRow, day: date | None = None) -> schemas.SpendingLineItem:
    if r.source == "checking":
        description = r.row.description or "(no description)"
    else:
        description = r.row.merchant or "(no merchant)"
    return schemas.SpendingLineItem(
        date=day or r.row.date, description=description, amount=r.verdict.amount, source=r.source,
    )


@router.get("/daily", response_model=list[schemas.DailySpendEntry])
def spending_daily(
    start: date = Query(...),
    end: date = Query(...),
    account_id: Optional[int] = None,
    card_id: Optional[int] = None,
    variable_only: bool = False,
    by_purchase_date: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """Net spend per day over [start, end], every day present (zero filled).
    Days are posting dates unless `by_purchase_date` (Daily tab only)."""
    if end < start:
        raise HTTPException(status_code=400, detail="end must not be before start")
    if (end - start).days > 365:
        raise HTTPException(status_code=400, detail="range is limited to 366 days")
    return [
        schemas.DailySpendEntry(date=d, total=total, count=count)
        for d, total, count in daily_totals(
            db, user.id, start, end, by_purchase_date=by_purchase_date,
            account_id=account_id, card_id=card_id, variable_only=variable_only)
    ]


@router.get("/daily-patterns", response_model=schemas.DailyPatterns)
def spending_daily_patterns(
    account_id: Optional[int] = None,
    card_id: Optional[int] = None,
    variable_only: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """When the big-spend days fall over the last 12 months (context only)."""
    p = daily_patterns(
        db, user.id, _today(), account_id=account_id, card_id=card_id, variable_only=variable_only)
    return schemas.DailyPatterns(
        enough_history=p.enough_history, window_start=p.window_start, window_end=p.window_end,
        threshold=p.threshold, big_day_count=p.big_day_count,
        weekdays=p.weekdays or [], month_parts=p.month_parts or [],
        top_dates_of_month=p.top_dates_of_month or [],
        top_days=[schemas.DailySpendEntry(date=d, total=t, count=c) for d, t, c in p.top_days or []],
        no_spend_days=p.no_spend_days, quiet_weekdays=p.quiet_weekdays or [],
    )


@router.get("/insights", response_model=schemas.SpendingInsights)
def spending_insights(
    year: int = Query(..., ge=2000, le=2100),
    month: int = Query(..., ge=1, le=12),
    account_id: Optional[int] = None,
    card_id: Optional[int] = None,
    variable_only: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """What changed this month: hot / cooling categories, new merchants and the
    largest charge. Context only; feeds no budget figure."""
    result = month_insights(
        db, user.id, year, month, _today(),
        account_id=account_id, card_id=card_id, variable_only=variable_only)
    return schemas.SpendingInsights(
        hot=[schemas.CategoryMove(**vars(m)) for m in result.hot],
        cooling=[schemas.CategoryMove(**vars(m)) for m in result.cooling],
        new_merchants=[schemas.MerchantSpendingEntry(name=n, total=t, count=c) for n, t, c in result.new_merchants],
        largest=_line_item(result.largest) if result.largest is not None else None,
    )


def _history_response(name: str, h) -> schemas.SpendingHistory:
    return schemas.SpendingHistory(
        name=name,
        months=[schemas.HistoryMonth(month=m, total=t) for m, t in h.months],
        average=h.average,
        pace_average=h.pace_average,
        top=None if h.top is None else [schemas.MerchantSpendingEntry(name=n, total=t, count=c) for n, t, c in h.top],
        recent=None if h.recent is None else [_line_item(r) for r in h.recent],
    )


@router.get("/category-history", response_model=schemas.SpendingHistory)
def spending_category_history(
    category_id: int,
    months: int = 12,
    account_id: Optional[int] = None,
    card_id: Optional[int] = None,
    variable_only: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """Month-by-month spend for one category (a parent includes its children).
    A category that is not the caller's is 404. Context only."""
    category = db.query(models.Category).filter(
        models.Category.id == category_id, models.Category.user_id == user.id).first()
    if category is None:
        raise HTTPException(status_code=404, detail="Category not found")
    ids = [category.id] + [
        cid for (cid,) in db.query(models.Category.id).filter(
            models.Category.parent_id == category.id, models.Category.user_id == user.id)
    ]
    h = category_history(
        db, user.id, ids, months, _today(),
        account_id=account_id, card_id=card_id, variable_only=variable_only)
    return _history_response(category.name, h)


@router.get("/merchant-history", response_model=schemas.SpendingHistory)
def spending_merchant_history(
    name: str = Query(..., min_length=1, max_length=200),
    months: int = 12,
    account_id: Optional[int] = None,
    card_id: Optional[int] = None,
    variable_only: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """Month-by-month spend for one merchant, matched on its display name, with
    its last charges. Context only."""
    h = merchant_history(
        db, user.id, name, months, _today(),
        account_id=account_id, card_id=card_id, variable_only=variable_only)
    return _history_response(name, h)


@router.get("/recent", response_model=list[schemas.RecentActivityItem])
def spending_recent(
    limit: int = Query(default=10, ge=1, le=50),
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """The Dashboard's 'Recent transactions' card: newest checking + card
    activity merged into one feed, same exclusions as the Spending page."""
    return get_recent_activity(db, user.id, limit)


@router.get("/monthly-by-category", response_model=list[schemas.MonthlyCategoryRow])
def spending_monthly_by_category(
    start: date = Query(...),
    end: date = Query(...),
    account_id: Optional[int] = None,
    card_id: Optional[int] = None,
    variable_only: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    categories = db.query(models.Category).filter(models.Category.user_id == user.id).all()
    cat_map = {c.id: c for c in categories}

    # Group by the budget category the transaction is actually assigned to --
    # the leaf -- rather than rolling everything up into Necessities/Wants/
    # Charity. The three top-level buckets are a classification of spending,
    # not a thing you budget against, so a chart built on them can't answer
    # "which category ran hot this month". Transactions filed directly on a
    # parent keep that parent as their own group instead of being dropped.
    def group_id(cat_id: int) -> Optional[int]:
        c = cat_map.get(cat_id)
        return None if c is None else c.id

    results: dict[str, dict[int, Decimal]] = {}
    for r in _spend_rows(db, user.id, start, end, account_id=account_id, card_id=card_id, variable_only=variable_only):
        if not r.category_id:
            continue
        tc = group_id(r.category_id)
        if tc is None:
            continue
        month = r.row.date.strftime("%Y-%m")
        results.setdefault(month, {})
        results[month][tc] = results[month].get(tc, Decimal("0")) + r.verdict.amount

    # Leaf categories are numerous enough that stacking every one of them
    # produces an unreadable chart, so only the biggest get their own band
    # across the whole range and the tail collapses into a single "Everything else".
    # Ranking spans the range rather than each month so a category keeps the
    # same colour band month to month.
    span_totals: dict[int, Decimal] = {}
    for month_data in results.values():
        for cid, amt in month_data.items():
            span_totals[cid] = span_totals.get(cid, Decimal("0")) + amt
    ranked = sorted(span_totals.items(), key=lambda kv: kv[1], reverse=True)
    named_ids = _named_keys(ranked, _budgeted_category_ids(db, user.id))

    output = []
    for month in sorted(results.keys()):
        month_data = results[month]
        total = sum(month_data.values(), Decimal("0"))
        cats = [
            schemas.CategoryMonthlyTotal(
                category_id=cid,
                category_name=cat_map[cid].name,
                color=cat_map[cid].color,
                total=amt,
            )
            for cid, amt in sorted(
                ((cid, amt) for cid, amt in month_data.items() if cid in named_ids and amt > 0),
                key=lambda kv: span_totals[kv[0]], reverse=True,
            )
        ]
        # Net-positive tail categories only. The band total also nets in any
        # net-refund tail category, which has no drillable spend of its own, so
        # the drill list is the band's spending, not necessarily its exact sum.
        collapsed = sorted(
            cid for cid, amt in month_data.items() if cid not in named_ids and amt > 0
        )
        other = sum(
            (amt for cid, amt in month_data.items() if cid not in named_ids),
            Decimal("0"),
        )
        if other > 0:
            cats.append(schemas.CategoryMonthlyTotal(
                category_id=_OTHER_CATEGORY_ID, category_name=_OTHER_CATEGORY_NAME,
                color="#9ca3af", total=other,
            ))
        output.append(schemas.MonthlyCategoryRow(
            month=month, total=total, categories=cats,
            collapsed_category_ids=collapsed if other > 0 else [],
        ))
    # The average reads the bands as drawn (a category's refund-only month has
    # no band and counts as $0), averaged over the full months shown.
    averages = monthly_averages(
        {row.month: {c.category_id: c.total for c in row.categories} for row in output},
        date.today().strftime("%Y-%m"),
    )
    if averages is not None:
        for row in output:
            for c in row.categories:
                c.monthly_average = averages[c.category_id]
    return output


@router.get("/by-category", response_model=schemas.SpendingOverview)
def spending_by_category(
    start: date = Query(...),
    end: date = Query(...),
    account_id: Optional[int] = None,
    card_id: Optional[int] = None,
    variable_only: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    categories = db.query(models.Category).filter(
        models.Category.user_id == user.id,
    ).all()

    cards = db.query(models.CreditCard).filter(
        models.CreditCard.user_id == user.id,
    ).all()
    card_map = {c.id: c.name for c in cards}

    # Build sub-category -> {source_label: amount} from the real-spending
    # rule: refunds net, so a line (and its breakdown) can go negative.
    sub_breakdown: dict[int, dict[str, Decimal]] = {}
    for r in _spend_rows(db, user.id, start, end, account_id=account_id, card_id=card_id, variable_only=variable_only):
        if not r.category_id:
            continue
        label = "Checking" if r.source == "checking" else card_map.get(r.row.card_id, "Credit Card")
        sub_breakdown.setdefault(r.category_id, {})
        sub_breakdown[r.category_id][label] = (
            sub_breakdown[r.category_id].get(label, Decimal("0")) + r.verdict.amount
        )

    # Budgets come from the Set Budgets plan (Committed from Recurring +
    # Flexible, a parent line counting as its group's total), scaled to the
    # range. Reading raw allocations here added a parent line to its
    # children's lines and disagreed with Track Budgets for the same month.
    from backend.services.budget_plan import plan_budgets_for_range
    row_budget, top_budget = plan_budgets_for_range(db, user, start, end)

    # Build top-level → sub-categories
    top_categories = [c for c in categories if c.parent_id is None and c.type == "expense"]

    result: list[schemas.SpendingTopLevel] = []
    total_budgeted = Decimal("0")
    total_actual = Decimal("0")

    for top in sorted(top_categories, key=lambda c: c.sort_order):
        children_out: list[schemas.SpendingSubCategory] = []
        top_actual = Decimal("0")

        for child in sorted(top.children, key=lambda c: c.sort_order):
            breakdown = sub_breakdown.get(child.id, {})
            actual = sum(breakdown.values(), Decimal("0"))
            budgeted = row_budget.get(child.id, Decimal("0"))
            top_actual += actual
            children_out.append(schemas.SpendingSubCategory(
                category_id=child.id,
                category_name=child.name,
                color=child.color,
                budgeted=budgeted,
                actual=actual,
                variance=budgeted - actual,
                breakdown_by_source=breakdown,
            ))

        # Also catch transactions categorized directly to top-level
        top_direct = sub_breakdown.get(top.id, {})
        top_direct_actual = direct_actual(top_direct)
        top_actual += top_direct_actual
        # The group's Budget from the plan: its rows' Budgets, or its parent
        # line when that is larger (the line is the group's total).
        top_budgeted = top_budget.get(top.id, Decimal("0"))

        total_budgeted += top_budgeted
        total_actual += top_actual

        result.append(schemas.SpendingTopLevel(
            category_id=top.id,
            category_name=top.name,
            color=top.color,
            budgeted=top_budgeted,
            actual=top_actual,
            variance=top_budgeted - top_actual,
            is_discretionary=bool(getattr(top, "is_discretionary", False)),
            direct_actual=top_direct_actual,
            children=children_out,
        ))

    # Discretionary is a LEAF property, not a top-level one: Groceries sits
    # under "Necessities" (fixed) while Shopping/Food & Drinks sit under
    # "Wants". Summing only top-level rows would file Groceries as fixed and
    # miss it entirely. So walk every category and attribute each one's own
    # spend by its own flag, parent be damned.
    disc_actual = Decimal("0")
    disc_budgeted = Decimal("0")
    disc_ids: list[int] = []
    for cat in categories:
        if not getattr(cat, "is_discretionary", False):
            continue
        own_spend = sum(sub_breakdown.get(cat.id, {}).values(), Decimal("0"))
        disc_actual += own_spend
        disc_budgeted += row_budget.get(cat.id, Decimal("0"))
        disc_ids.append(cat.id)

    # The same split by source, over the same categories as the headlines:
    # every category's own spend, filed by its own discretionary flag.
    counted_ids = [t.category_id for t in result] + [
        ch.category_id for t in result for ch in t.children
    ]
    fixed_ids = [i for i in counted_ids if i not in set(disc_ids)]
    disc_by_source = merge_breakdowns(sub_breakdown.get(i, {}) for i in disc_ids)
    fixed_by_source = merge_breakdowns(sub_breakdown.get(i, {}) for i in fixed_ids)
    total_by_source = merge_breakdowns([disc_by_source, fixed_by_source])

    return schemas.SpendingOverview(
        start_date=start,
        end_date=end,
        categories=result,
        total_budgeted=total_budgeted,
        total_actual=total_actual,
        total_variance=total_budgeted - total_actual,
        discretionary_actual=disc_actual,
        discretionary_budgeted=disc_budgeted,
        fixed_actual=total_actual - disc_actual,
        discretionary_left=discretionary_left(disc_budgeted, disc_actual),
        discretionary_by_source=disc_by_source,
        fixed_by_source=fixed_by_source,
        total_by_source=total_by_source,
    )


@router.get("/by-card", response_model=list[schemas.SpendingTopLevel])
def spending_by_card(
    card_id: int,
    start: date = Query(...),
    end: date = Query(...),
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    card = db.query(models.CreditCard).filter(
        models.CreditCard.id == card_id,
        models.CreditCard.user_id == user.id,
    ).first()
    if not card:
        return []

    categories = db.query(models.Category).filter(
        models.Category.user_id == user.id,
    ).all()

    sub_totals: dict[int, Decimal] = {}
    for r in _spend_rows(db, user.id, start, end, card_id=card_id, include_checking=False):
        if r.category_id:
            sub_totals[r.category_id] = sub_totals.get(r.category_id, Decimal("0")) + r.verdict.amount
    top_categories = [c for c in categories if c.parent_id is None and c.type == "expense"]
    result: list[schemas.SpendingTopLevel] = []

    for top in sorted(top_categories, key=lambda c: c.sort_order):
        children_out = []
        top_actual = Decimal("0")
        for child in sorted(top.children, key=lambda c: c.sort_order):
            actual = sub_totals.get(child.id, Decimal("0"))
            top_actual += actual
            children_out.append(schemas.SpendingSubCategory(
                category_id=child.id,
                category_name=child.name,
                color=child.color,
                budgeted=Decimal("0"),
                actual=actual,
                variance=Decimal("0"),
                breakdown_by_source={card.name: actual} if actual else {},
            ))
        result.append(schemas.SpendingTopLevel(
            category_id=top.id,
            category_name=top.name,
            color=top.color,
            budgeted=Decimal("0"),
            actual=top_actual,
            variance=Decimal("0"),
            children=children_out,
        ))
    return result


@router.get("/available-to-spend", response_model=schemas.AvailableToSpend)
def available_to_spend(
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    from backend.services.available_to_spend import available_to_spend as compute
    return compute(db, user, date.today())


@router.get("/budget-snapshot", response_model=schemas.BudgetSnapshot)
def budget_snapshot(
    account_id: int = Query(...),
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    account = db.query(models.Account).filter(
        models.Account.id == account_id,
        models.Account.user_id == user.id,
    ).first()
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    return compute_budget_snapshot(db, user, account_id)


@router.get("/yearly-trends", response_model=list[schemas.YearlyTrendEntry])
def spending_yearly_trends(
    years: int = Query(default=3, ge=1, le=5),
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    current_year = date.today().year
    result = []
    for year in range(current_year - years + 1, current_year + 1):
        months_data: dict[str, Decimal] = {str(m): Decimal("0") for m in range(1, 13)}
        for r in _spend_rows(db, user.id, date(year, 1, 1), date(year, 12, 31)):
            months_data[str(r.row.date.month)] += r.verdict.amount
        result.append(schemas.YearlyTrendEntry(year=year, months=months_data))
    return result


@router.get("/rolling-monthly", response_model=list[schemas.RollingMonthEntry])
def spending_rolling_monthly(
    months: int = Query(default=24, ge=1, le=60),
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    today = date.today()
    # Calculate start: go back `months` calendar months
    start_year = today.year
    start_month = today.month - months + 1
    while start_month <= 0:
        start_month += 12
        start_year -= 1
    start = date(start_year, start_month, 1)

    results: dict[str, dict[str, Decimal]] = {}
    for r in _spend_rows(db, user.id, start, today):
        key = r.row.date.strftime("%Y-%m")
        bucket = results.setdefault(key, {"checking": Decimal("0"), "cards": Decimal("0")})
        bucket["checking" if r.source == "checking" else "cards"] += r.verdict.amount

    return [
        schemas.RollingMonthEntry(
            month=m,
            total=results[m]["checking"] + results[m]["cards"],
            checking=results[m]["checking"],
            cards=results[m]["cards"],
        )
        for m in sorted(results.keys())
    ]


@router.get("/summary/{year}/{month}", response_model=schemas.MonthlySummary)
def monthly_summary(
    year: int,
    month: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    from backend.services.summary_generator import generate_summary
    return generate_summary(db, user.id, year, month)


@router.get("/sankey/{year}/{month}", response_model=schemas.SankeyResponse)
def spending_sankey(
    year: int,
    month: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    first_day = date(year, month, 1)
    last_day = date(year, month, calendar.monthrange(year, month)[1])

    income_totals: dict[str, Decimal] = {}
    expense_totals: dict[str, Decimal] = {}

    # The real-spending rule decides every flow: transfers and card payoffs
    # are neither income nor spending, refunds net against their category,
    # and an income-category debit (a paycheck reversal) reduces income.
    for r in classified_rows(db, user.id, first_day, last_day):
        cat_name = r.row.category.name if r.row.category else "Uncategorized"
        if r.verdict.kind == "income":
            income_totals[cat_name] = income_totals.get(cat_name, Decimal("0")) + r.verdict.amount
        elif r.verdict.kind == "spend":
            expense_totals[cat_name] = expense_totals.get(cat_name, Decimal("0")) + r.verdict.amount

    # A flow diagram can't draw a zero or negative flow, so a category whose
    # refunds met or exceeded its charges (or a fully reversed income line)
    # is left off the diagram; the Spending page totals still carry it.
    income_totals = {k: v for k, v in income_totals.items() if v > 0}
    expense_totals = {k: v for k, v in expense_totals.items() if v > 0}

    # More than _MAX_STACK_CATEGORIES distinct expense categories makes the
    # diagram unreadable -- collapse the tail into "Everything else", same pattern the
    # stacked monthly-by-category chart already uses. "Uncategorized" is
    # diagnostic (it's the signal the user needs to notice he should categorize
    # more), so it's exempt from collapsing regardless of its size.
    ranked_expenses = sorted(
        (kv for kv in expense_totals.items() if kv[0] != "Uncategorized"),
        key=lambda kv: kv[1], reverse=True,
    )
    budgeted_names = {
        c.name for c in db.query(models.Category).filter(
            models.Category.user_id == user.id,
            models.Category.id.in_(_budgeted_category_ids(db, user.id)),
        )
    }
    named_expense_names = _named_keys(ranked_expenses, budgeted_names)
    other_total = sum(
        (amt for name, amt in ranked_expenses if name not in named_expense_names),
        Decimal("0"),
    )
    grouped_expense_totals: dict[str, Decimal] = {
        name: amt for name, amt in expense_totals.items()
        if name == "Uncategorized" or name in named_expense_names
    }
    expense_totals = grouped_expense_totals

    nodes: list[schemas.SankeyNode] = []
    links: list[schemas.SankeyLink] = []

    for name in income_totals:
        nodes.append(schemas.SankeyNode(id=f"income:{name}", name=name, type="income"))
    for name in expense_totals:
        nodes.append(schemas.SankeyNode(id=f"expense:{name}", name=name, type="expense"))
    if other_total > 0:
        nodes.append(schemas.SankeyNode(id=_OTHER_SANKEY_ID, name=_OTHER_CATEGORY_NAME, type="expense"))

    # Total income pool node that aggregates all income
    has_expense = bool(expense_totals) or other_total > 0
    if income_totals and has_expense:
        nodes.append(schemas.SankeyNode(id="income:__total__", name="Total Income", type="income_total"))
        for name, amount in income_totals.items():
            links.append(schemas.SankeyLink(source=f"income:{name}", target="income:__total__", value=amount))
        for name, amount in expense_totals.items():
            links.append(schemas.SankeyLink(source="income:__total__", target=f"expense:{name}", value=amount))
        if other_total > 0:
            links.append(schemas.SankeyLink(source="income:__total__", target=_OTHER_SANKEY_ID, value=other_total))

    return schemas.SankeyResponse(nodes=nodes, links=links)


# ── Merchant Spending ─────────────────────────────────────────────────────────

@router.get("/by-merchant", response_model=list[schemas.MerchantSpendingEntry])
def spending_by_merchant(
    start: date = Query(...),
    end: date = Query(...),
    account_id: Optional[int] = None,
    card_id: Optional[int] = None,
    limit: int = Query(default=50, le=200),
    variable_only: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    ranked = merchant_totals(db, user.id, start, end, account_id=account_id, card_id=card_id, limit=limit, variable_only=variable_only)
    return [schemas.MerchantSpendingEntry(name=name, total=total, count=count) for name, total, count in ranked]


@router.get("/weekly-digest", response_model=schemas.WeeklyDigest)
def get_weekly_digest(
    account_id: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    return generate_weekly_digest(db, user, account_id)


@router.get("/monthly-digest", response_model=schemas.MonthlyDigest)
def get_monthly_digest(
    account_id: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    return generate_monthly_digest(db, user, account_id)


# ── Tax Summary ───────────────────────────────────────────────────────────────

@router.get("/tax-summary")
def tax_summary(
    year: int,
    format: str = "json",
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    start = date(year, 1, 1)
    end = date(year, 12, 31)
    rows_q = (
        db.query(models.Transaction)
        .join(models.Category, models.Transaction.category_id == models.Category.id)
        .filter(
            models.Transaction.user_id == user.id,
            models.Transaction.date >= start,
            models.Transaction.date <= end,
            models.Transaction.is_actual == True,
            models.Category.tax_deductible == True,
        )
        .order_by(models.Transaction.date)
        .all()
    )
    rows = [
        schemas.TaxSummaryRow(
            date=t.date,
            description=t.description,
            amount=t.amount,
            category_name=t.category.name if t.category else "",
        )
        for t in rows_q
    ]
    total = sum(r.amount for r in rows)

    if format == "csv":
        import csv
        import io
        from fastapi.responses import StreamingResponse
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["Date", "Description", "Amount", "Category"])
        for r in rows:
            writer.writerow([str(r.date), r.description, float(r.amount), r.category_name])
        writer.writerow(["", "TOTAL", float(total), ""])
        buf.seek(0)
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=tax_summary_{year}.csv"},
        )

    return schemas.TaxSummaryResponse(year=year, rows=rows, total_amount=total)


@router.get("/tax-estimate")
def tax_estimate(
    year: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """Return full tax liability estimate using the user's saved tax profile."""
    from backend.services.tax_service import estimate_taxes

    if not user.annual_salary:
        return {"error": "No tax profile configured. Add salary and filing info in Settings → Profile."}

    # Sum deductible transactions for the year
    from datetime import date as _date
    deductible = db.query(
        func.sum(models.Transaction.amount)
    ).join(
        models.Category, models.Transaction.category_id == models.Category.id
    ).filter(
        models.Transaction.user_id == user.id,
        models.Transaction.date >= _date(year, 1, 1),
        models.Transaction.date <= _date(year, 12, 31),
        models.Transaction.is_actual == True,
        models.Category.tax_deductible == True,
        models.Transaction.amount < 0,
    ).scalar() or Decimal("0")
    deductible_amount = abs(deductible)

    # Add manually entered itemized deductions from the user's tax profile
    itemized_total = sum(
        Decimal(str(v)) for v in [
            user.itemized_mortgage_interest,
            user.itemized_donations,
            user.itemized_salt,
            user.itemized_property_tax,
            user.itemized_other,
        ] if v is not None
    )
    total_deductible = deductible_amount + itemized_total

    from backend.services.bonus_plans import (
        bonus_gross, is_bonus_shaped, payout_date, plans_by_item, salary_for_year,
    )
    from backend.services.forecast_engine import pay_year_dates, paycheck_item_ids

    # Raise-aware salary for the year, falling back to the flat figure.
    salary = salary_for_year(user, year) or Decimal(str(user.annual_salary))

    # The year's bonuses (pay date, gross); unknown amounts are skipped.
    plans = {
        item_id: plan for item_id, plan in plans_by_item(db, user.id).items()
        if is_bonus_shaped(plan.recurring_item) and plan.recurring_item.is_active
    }
    bonuses = []
    for plan in plans.values():
        gross = bonus_gross(plan, user, year)
        if gross is not None:
            bonuses.append((payout_date(plan.recurring_item, year), gross))

    # Paychecks in the year, and left after the pay stub's date, from the
    # same paycheck items the forecast uses, counted across the whole year
    # from each item's schedule pattern (pay_year_dates honors end_date but
    # ignores start_date, which is usually only when the item was entered,
    # unless the item replaces one that ended earlier in the year; a year no
    # item applies to is counted in full on today's schedule).
    as_of = user.tax_withholding_as_of
    income_items = db.query(models.RecurringItem).filter(
        models.RecurringItem.user_id == user.id,
        models.RecurringItem.type == models.RecurringType.income,
        models.RecurringItem.is_active == True,
    ).all()
    pay_ids = paycheck_item_ids(income_items, user.ss_gross_per_paycheck, set(plans))
    paychecks_in_year = paychecks_remaining = None
    if pay_ids:
        pay_items = [i for i in income_items if i.id in pay_ids]
        dates = pay_year_dates(pay_items, year)
        paychecks_in_year = len(dates)
        if as_of is None or as_of.year < year:
            paychecks_remaining = paychecks_in_year
        else:
            paychecks_remaining = sum(1 for d in dates if d > as_of)
    # When no paycheck item matches, estimate_taxes assumes 26 a year.

    def _dec(v):
        return Decimal(str(v)) if v is not None else None

    result = estimate_taxes(
        filing_status=user.tax_filing_status or "single",
        state=user.tax_state or "TX",
        gross_income=salary,
        other_income=Decimal(str(user.other_income or 0)),
        deductible_expenses=total_deductible,
        federal_withheld=Decimal(str(user.federal_withholding_ytd or 0)),
        state_withheld=Decimal(str(user.state_withholding_ytd or 0)),
        year=year,
        bonuses=bonuses,
        pretax_per_paycheck=_dec(user.pretax_per_paycheck),
        federal_per_paycheck=_dec(user.federal_withheld_per_paycheck),
        state_per_paycheck=_dec(user.state_withheld_per_paycheck),
        withholding_as_of=as_of,
        paychecks_in_year=paychecks_in_year,
        paychecks_remaining=paychecks_remaining,
    )
    result["year"] = year
    # result["bracket_year"] is the table year actually used (the nearest
    # bundled one when `year` isn't bundled), so the UI can warn on a mismatch
    # rather than silently applying another year's brackets.
    result["itemized_breakdown"] = {
        "mortgage_interest": float(user.itemized_mortgage_interest or 0),
        "donations": float(user.itemized_donations or 0),
        "salt": float(user.itemized_salt or 0),
        "property_tax": float(user.itemized_property_tax or 0),
        "other": float(user.itemized_other or 0),
        "transaction_deductibles": float(deductible_amount),
    }
    return result
