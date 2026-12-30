from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session
from backend import models
from backend import schemas
from backend.dependencies import get_db, get_current_user
from backend.services.contingency import emergency_fund_balance as _emergency_fund_balance
from backend.services.month_base import budget_allocation_total
from backend.services.recurring_math import monthly_equivalent as _monthly_equivalent
from backend.routers._shared import owned_or_404

router = APIRouter(prefix="/recurring", tags=["recurring"])


def _today() -> date:
    # Indirection so tests can pin "today" without patching the date class.
    return date.today()


def _months_until(today: date, end: date) -> int:
    """Whole months from today to `end`, floored at 0 once it has passed.

    An item already past its end date reports 0 rather than a negative --
    it is still listed (an active item past its term is worth seeing) but
    has no runway left to report.
    """
    if end <= today:
        return 0
    months = (end.year - today.year) * 12 + (end.month - today.month)
    if end.day < today.day:
        months -= 1
    return max(months, 0)


@router.get("", response_model=list[schemas.RecurringOut])
def list_recurring(
    active_only: bool = True,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    q = db.query(models.RecurringItem).filter(models.RecurringItem.user_id == user.id)
    if active_only:
        q = q.filter(models.RecurringItem.is_active == True)
    return q.order_by(models.RecurringItem.day_of_month).all()


@router.post("", response_model=schemas.RecurringOut, status_code=status.HTTP_201_CREATED)
def create_recurring(
    body: schemas.RecurringCreate,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    _assert_account_owned(db, user.id, body.account_id)
    if body.owner_id is not None:
        owned_or_404(db, models.HouseholdMember, body.owner_id, user.id, "Household member not found")
    data = body.model_dump()
    _assert_season_fits(data["frequency"], data["month_of_year"], data["active_months"])
    data["active_months"] = models.encode_active_months(data["active_months"])
    item = models.RecurringItem(user_id=user.id, **data)
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.get("/suggestions", response_model=list[schemas.RecurringSuggestion])
def get_suggestions(
    min_occurrences: int = 2,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    from backend.services.recurring_detector import detect_patterns
    return detect_patterns(db, user.id, min_occurrences=min_occurrences)


# Declared BEFORE /{item_id} on purpose: FastAPI matches routes in
# declaration order, so the other way round "triage" is read as an item_id
# and this endpoint 422s instead of answering.
@router.get("/triage", response_model=schemas.TriageOut)
def get_triage(
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    from backend.services.recurring_triage import build_triage
    return build_triage(db, user.id)


def _triage_call(fn, *args):
    from backend.services.recurring_triage import TriageError, TriageNotFound
    try:
        return fn(*args)
    except TriageNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except TriageError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/triage/classify", response_model=schemas.TriageClassifyResult)
def triage_classify(
    body: schemas.TriageClassify,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    from backend.services.recurring_triage import classify
    return _triage_call(classify, db, user.id, body)


@router.post("/triage/dismiss")
def triage_dismiss(
    body: schemas.TriageDismiss,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    from backend.services.recurring_triage import dismiss
    _triage_call(dismiss, db, user.id, body.pattern_key)
    return {"ok": True}


@router.post("/triage/duplicate", response_model=schemas.TriageDuplicateResult)
def triage_duplicate(
    body: schemas.TriageDuplicateAction,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    from backend.services.recurring_triage import mark_duplicate
    return _triage_call(mark_duplicate, db, user.id, body.keep_id, body.deactivate_id)


# Declared BEFORE /{item_id} on purpose: FastAPI matches routes in
# declaration order, so the other way round "breakdown" is read as an
# item_id and this endpoint 422s instead of answering.
@router.get("/breakdown", response_model=schemas.RecurringBreakdown)
def get_breakdown(
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """Recurring commitments split by whether they ever stop.

    Answers three things at once: what life costs indefinitely (ongoing),
    what is temporary and when it frees up (ending, soonest first), and how
    much of the monthly burn is each.
    """
    all_items = db.query(models.RecurringItem).filter(
        models.RecurringItem.user_id == user.id,
    ).all()
    items = [i for i in all_items if i.is_active]
    # Scoped to this user only -- an item's category_id is looked up through
    # this dict, so a category belonging to someone else (or since deleted)
    # simply misses and the item falls into Unclassified rather than leaking
    # a foreign category's name into this user's rollup.
    categories = {
        c.id: c for c in db.query(models.Category).filter(
            models.Category.user_id == user.id,
        ).all()
    }
    # Scoped to this user only, same reasoning as `categories` above -- an
    # item's owner_id is looked up through this dict, so a household member
    # belonging to someone else (or since deleted) simply misses and the
    # item falls into Family rather than leaking a foreign member's name.
    household_members = {
        m.id: m for m in db.query(models.HouseholdMember).filter(
            models.HouseholdMember.user_id == user.id,
        ).all()
    }
    # Scoped to this user only, same reasoning as `categories`/
    # `household_members` above -- an item's card_id/account_id is looked up
    # through these dicts, so a card or account belonging to a different
    # user (or since deleted) simply misses and the item is left out of
    # by_account rather than leaking a foreign holder's name into it.
    cards = {
        c.id: c for c in db.query(models.CreditCard).filter(
            models.CreditCard.user_id == user.id,
        ).all()
    }
    accounts = {
        a.id: a for a in db.query(models.Account).filter(
            models.Account.user_id == user.id,
        ).all()
    }

    today = date.today()
    ongoing: list[schemas.RecurringBreakdownItem] = []
    ending: list[schemas.RecurringBreakdownItem] = []
    ongoing_monthly = Decimal("0")
    ending_monthly = Decimal("0")
    income_monthly = Decimal("0")
    expense_monthly = Decimal("0")
    groups: dict[int | None, dict] = {}
    owner_groups: dict[int | None, dict] = {}
    # Keyed by (kind, id) rather than a bare id -- accounts and credit cards
    # are separate tables with independent primary keys, so an account and a
    # card can validly share the same numeric id for this user; a bare-int
    # key would silently conflate their buckets.
    account_groups: dict[tuple[str, int], dict] = {}
    # (list, group category id) -> bucket for the Recurring page's grouped lists.
    list_group_buckets: dict[tuple[str, int], dict] = {}

    def _group(group_id: int | None, group_name: str) -> dict:
        return groups.setdefault(group_id, {
            "group_id": group_id, "group_name": group_name,
            "monthly": Decimal("0"), "categories": {}, "items": [],
        })

    def _owner_group(owner_id: int | None, owner_name: str) -> dict:
        return owner_groups.setdefault(owner_id, {
            "owner_id": owner_id, "owner_name": owner_name, "monthly": Decimal("0"), "items": [],
        })

    def _account_group(kind: str, group_id: int, group_name: str) -> dict:
        # No None key here, unlike `_group`/`_owner_group` -- there is no
        # Unclassified/Family equivalent for by_account (see RecurringBreakdown
        # schema docstring), so this is only ever called with a resolved
        # account/card id, and only once that holder is about to get an item.
        # `kind` disambiguates the dict key only -- the emitted group_id below
        # is still the bare account.id/card.id the API contract promises.
        return account_groups.setdefault((kind, group_id), {
            "group_id": group_id, "group_name": group_name,
            "monthly": Decimal("0"), "categories": {}, "items": [],
        })

    for item in items:
        monthly = _monthly_equivalent(item, today.month)
        out = schemas.RecurringBreakdownItem(
            id=item.id, name=item.name, amount=item.amount, type=item.type,
            frequency=item.frequency, monthly_equivalent=monthly,
            end_date=item.end_date,
            months_remaining=_months_until(today, item.end_date) if item.end_date else None,
        )
        is_expense = item.type == models.RecurringType.expense
        if item.end_date:
            ending.append(out)
            if is_expense:
                ending_monthly += monthly
        else:
            ongoing.append(out)
            if is_expense:
                ongoing_monthly += monthly

        if item.type == models.RecurringType.income:
            income_monthly += monthly
        elif is_expense:
            # credit_card_payment falls through neither branch: it pays off
            # card charges already counted elsewhere, so folding it in here
            # would double-count that spending.
            expense_monthly += monthly

            owner = household_members.get(item.owner_id) if item.owner_id else None
            if owner is not None:
                og = _owner_group(owner.id, owner.name)
            else:
                # owner_id is None (never tagged) or points at a member that
                # no longer resolves for this user -- both read as Family.
                og = _owner_group(None, "Family")
            og["items"].append(out)
            og["monthly"] += monthly

            # list_groups: the item's top-level category, if flagged. A
            # missing/foreign category never groups.
            top = None
            if item.category_id:
                c = categories.get(item.category_id)
                if c is not None:
                    top = c if c.parent_id is None else categories.get(c.parent_id)
            if top is not None and top.parent_id is None and top.recurring_group:
                lst = "checking" if item.card_id is None else "card"
                b = list_group_buckets.setdefault((lst, top.id), {
                    "list": lst, "category_id": top.id, "name": top.name,
                    "monthly": Decimal("0"), "item_ids": [],
                })
                b["monthly"] += monthly
                b["item_ids"].append(item.id)

            cat = categories.get(item.category_id) if item.category_id else None
            if cat is None:
                g = _group(None, "Unclassified")
                g["items"].append(out)
                g["monthly"] += monthly
            elif cat.parent_id is None:
                g = _group(cat.id, cat.name)
                g["items"].append(out)
                g["monthly"] += monthly
            else:
                parent = categories.get(cat.parent_id)
                if parent is None:
                    g = _group(None, "Unclassified")
                    g["items"].append(out)
                    g["monthly"] += monthly
                else:
                    g = _group(parent.id, parent.name)
                    node = g["categories"].setdefault(cat.id, {
                        "category_id": cat.id, "category_name": cat.name,
                        "monthly": Decimal("0"), "items": [],
                    })
                    node["items"].append(out)
                    node["monthly"] += monthly
                    g["monthly"] += monthly

            # by_account: a card charge groups under the card, not the
            # checking account that eventually pays it off -- card_id wins
            # over account_id when both are set. Nests by the item's own
            # category_id directly (not its parent, unlike by_category above)
            # since the top-level axis here is the account/card, not the
            # category tree.
            if item.card_id is not None:
                kind, holder, holder_id = "card", cards.get(item.card_id), item.card_id
            else:
                kind, holder, holder_id = "account", accounts.get(item.account_id), item.account_id
            if holder is not None:
                ag = _account_group(kind, holder_id, holder.name)
                if cat is None:
                    ag["items"].append(out)
                else:
                    node = ag["categories"].setdefault(cat.id, {
                        "category_id": cat.id, "category_name": cat.name,
                        "monthly": Decimal("0"), "items": [],
                    })
                    node["items"].append(out)
                    node["monthly"] += monthly
                ag["monthly"] += monthly

    ending.sort(key=lambda i: i.end_date)

    list_groups = [
        schemas.RecurringListGroup(**b)
        for b in sorted(
            list_group_buckets.values(),
            key=lambda b: (b["list"] != "checking", -b["monthly"]),
        )
    ]

    unclassified = groups.pop(None, None)
    by_category = [
        schemas.RecurringCategoryGroup(
            group_id=g["group_id"], group_name=g["group_name"], monthly=g["monthly"],
            categories=sorted(
                (schemas.RecurringCategoryNode(
                    category_id=c["category_id"], category_name=c["category_name"],
                    monthly=c["monthly"],
                    items=sorted(c["items"], key=lambda i: i.monthly_equivalent, reverse=True),
                ) for c in g["categories"].values()),
                key=lambda n: n.monthly, reverse=True,
            ),
            items=sorted(g["items"], key=lambda i: i.monthly_equivalent, reverse=True),
        )
        for g in groups.values()
    ]
    by_category.sort(key=lambda g: g.monthly, reverse=True)
    if unclassified is not None:
        by_category.append(schemas.RecurringCategoryGroup(
            group_id=None, group_name="Unclassified", monthly=unclassified["monthly"],
            categories=[],
            items=sorted(unclassified["items"], key=lambda i: i.monthly_equivalent, reverse=True),
        ))

    # Family (owner_id=None, including any item whose tagged member no longer
    # resolves) is popped out and appended last -- same placement as
    # Unclassified above, and for the same reason: it's the default/fallback
    # bucket every item starts in, not a deliberately chosen grouping, so it
    # trails the named owners instead of competing with them for top spot.
    family = owner_groups.pop(None, None)
    by_owner = [
        schemas.RecurringOwnerGroup(
            owner_id=og["owner_id"], owner_name=og["owner_name"], monthly=og["monthly"],
            items=sorted(og["items"], key=lambda i: i.monthly_equivalent, reverse=True),
        )
        for og in owner_groups.values()
    ]
    by_owner.sort(key=lambda g: g.monthly, reverse=True)
    if family is not None:
        by_owner.append(schemas.RecurringOwnerGroup(
            owner_id=None, owner_name="Family", monthly=family["monthly"],
            items=sorted(family["items"], key=lambda i: i.monthly_equivalent, reverse=True),
        ))

    # No pop-and-append-last step here, unlike by_category/by_owner above --
    # there's no synthetic catch-all bucket for by_account, and every bucket
    # in account_groups was only created once it had at least one item, so
    # none of them are empty (Review Focus: no empty buckets).
    by_account = [
        schemas.RecurringCategoryGroup(
            group_id=g["group_id"], group_name=g["group_name"], monthly=g["monthly"],
            categories=sorted(
                (schemas.RecurringCategoryNode(
                    category_id=c["category_id"], category_name=c["category_name"],
                    monthly=c["monthly"],
                    items=sorted(c["items"], key=lambda i: i.monthly_equivalent, reverse=True),
                ) for c in g["categories"].values()),
                key=lambda n: n.monthly, reverse=True,
            ),
            items=sorted(g["items"], key=lambda i: i.monthly_equivalent, reverse=True),
        )
        for g in account_groups.values()
    ]
    by_account.sort(key=lambda g: g.monthly, reverse=True)

    inactive = [
        schemas.RecurringBreakdownItem(
            id=i.id, name=i.name, amount=i.amount, type=i.type, frequency=i.frequency,
            monthly_equivalent=_monthly_equivalent(i, today.month), end_date=i.end_date,
            months_remaining=_months_until(today, i.end_date) if i.end_date else None,
        )
        for i in sorted((i for i in all_items if not i.is_active), key=lambda i: i.name.lower())
    ]

    return schemas.RecurringBreakdown(
        ongoing=ongoing, ending=ending, inactive=inactive,
        ongoing_monthly=ongoing_monthly, ending_monthly=ending_monthly,
        income_monthly=income_monthly, expense_monthly=expense_monthly,
        by_category=by_category, by_owner=by_owner, by_account=by_account,
        list_groups=list_groups,
    )


# Declared BEFORE /{item_id} on purpose: FastAPI matches routes in
# declaration order, so the other way round "contingency" is read as an
# item_id and this endpoint 422s instead of answering.
@router.get("/contingency", response_model=schemas.ContingencyPlan)
def get_contingency(
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """Floor/surplus/cut-list for "what if income stopped" scenarios.

    floor is 3x essential monthly burn: active essential recurring expenses
    plus the Groceries budget allocation (groceries are rarely tracked as a
    recurring item, so the floor would understate real essential spend
    without it). surplus compares that floor against the emergency fund's
    actual balance. cut_list is every active non-essential expense, biggest
    first -- what a scenario can pause to close a shortfall.
    """
    items = db.query(models.RecurringItem).filter(
        models.RecurringItem.user_id == user.id,
        models.RecurringItem.is_active == True,
    ).all()

    today = date.today()
    # The floor covers the NEXT three calendar months, so a seasonal bill
    # (active_months) counts only in the months it actually runs.
    floor_months = [((today.month - 1 + k) % 12) + 1 for k in range(3)]
    essential_floor = Decimal("0")
    cut_list: list[schemas.ContingencyCutItem] = []
    for item in items:
        # Only type == expense counts, same exclusion get_breakdown uses --
        # credit_card_payment falls through here too, since it pays off card
        # charges already counted elsewhere and would double-count them.
        if item.type != models.RecurringType.expense:
            continue
        monthly = _monthly_equivalent(item, today.month)
        if item.is_essential:
            essential_floor += sum((_monthly_equivalent(item, m) for m in floor_months), Decimal("0"))
        else:
            cut_list.append(schemas.ContingencyCutItem(
                id=item.id, name=item.name, monthly_equivalent=monthly,
                is_paused=item.contingency_paused_at is not None,
            ))

    groceries = budget_allocation_total(db, user.id, "Groceries", today.year, today.month)
    floor = (essential_floor + groceries * 3).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    emergency_fund_balance = _emergency_fund_balance(db, user.id).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP,
    )

    surplus = (emergency_fund_balance - floor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    cut_list.sort(key=lambda i: i.monthly_equivalent, reverse=True)

    return schemas.ContingencyPlan(
        floor=floor,
        emergency_fund_balance=emergency_fund_balance,
        surplus=surplus,
        cut_list=cut_list,
    )


@router.get("/bills-to-confirm", response_model=list[schemas.BillToConfirmOut])
def get_bills_to_confirm(
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    from backend.services.bill_prompts import bills_to_confirm
    return bills_to_confirm(db, user.id, _today())


@router.get("/amount-drift", response_model=list[schemas.AmountDriftOut])
def get_amount_drift(
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    from backend.services.amount_drift import items_with_drift
    return items_with_drift(db, user.id, _today())


@router.post("/{item_id}/amount-drift", response_model=schemas.RecurringOut)
def answer_amount_drift(
    item_id: int,
    body: schemas.AmountDriftAnswer,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    from backend.services.amount_drift import answer_drift
    try:
        return answer_drift(db, user.id, item_id, body.action, _today())
    except LookupError:
        raise HTTPException(status_code=404, detail="No amount change to answer for this item")


# Declared BEFORE /{item_id} on purpose: FastAPI matches routes in
# declaration order, so the other way round "upcoming" is read as an
# item_id and this endpoint 422s instead of answering.
@router.get("/upcoming", response_model=list[schemas.UpcomingBillOut])
def get_upcoming(
    days: int = Query(30, ge=0, le=366),
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """Bills due within [today, today+days] -- the Dashboard's Upcoming
    Bills card.

    The Dashboard used to build this list itself from the raw `recurring`
    list: it read r.amount directly (ignoring any confirmed
    BillAmountOverride actual, so a bill with a known statement still showed
    its planning estimate) and matched only on day_of_month (so a
    yearly/quarterly item looked due every month). Both are fixed by
    reusing upcoming_bills(), the shared service both this endpoint and the
    daily email's own Upcoming list go through -- see its module docstring.
    """
    from backend.services.upcoming_bills import upcoming_bills

    today = _today()
    bills = upcoming_bills(db, user.id, today, days, types=[models.RecurringType.expense])

    rows = [
        schemas.UpcomingBillOut(
            recurring_item_id=b.recurring_item_id,
            name=b.name,
            due_date=b.due_date,
            amount=b.amount,
            estimated_amount=b.estimated_amount,
            is_actual=b.is_actual,
            card_id=b.card_id,
            charged_early=b.charged_early,
            charged_on=b.charged_on,
        )
        for b in bills
    ]
    rows.sort(key=lambda r: (r.due_date, r.name))
    return rows


# Declared BEFORE /{item_id} on purpose: FastAPI matches routes in
# declaration order, so the other way round "month-summary" is read as an
# item_id and this endpoint 422s instead of answering.
@router.get("/month-summary", response_model=schemas.MonthSummaryOut)
def get_month_summary(
    year: int,
    month: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    if not (1 <= month <= 12):
        raise HTTPException(status_code=400, detail="month must be between 1 and 12")
    if not (1 <= year <= 9999):
        raise HTTPException(status_code=400, detail="year must be between 1 and 9999")
    from backend.services.month_summary import build_month_summary
    return build_month_summary(db, user.id, year, month)


# Declared BEFORE /{item_id} on purpose: FastAPI matches routes in
# declaration order, so the other way round "floating-status" is read as
# an item_id and this endpoint 422s instead of answering.
@router.get("/floating-status", response_model=list[schemas.RecurringFloatingStatus])
def get_floating_status(
    year: int,
    month: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    if not (1 <= month <= 12):
        raise HTTPException(status_code=400, detail="month must be between 1 and 12")
    if not (1 <= year <= 9999):
        raise HTTPException(status_code=400, detail="year must be between 1 and 9999")
    from backend.services.recurring_floating_status import build_floating_status
    return build_floating_status(db, user.id, year, month)


@router.get("/{item_id}", response_model=schemas.RecurringOut)
def get_recurring(
    item_id: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    return _get_or_404(db, user.id, item_id)


@router.patch("/{item_id}", response_model=schemas.RecurringOut)
def update_recurring(
    item_id: int,
    body: schemas.RecurringUpdate,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    item = _get_or_404(db, user.id, item_id)
    updates = body.model_dump(exclude_unset=True)
    # RecurringUpdate is partial, so this can't be a field validator the way
    # RecurringCreate's is -- a PATCH that only sends is_floating=True has no
    # type/frequency in its own body to check against. Validate the MERGED
    # state (this PATCH's fields over the item's current ones) before
    # applying anything, so a half-applied update is never committed.
    merged_is_floating = updates.get("is_floating", item.is_floating)
    merged_type = updates.get("type", item.type)
    merged_frequency = updates.get("frequency", item.frequency)
    if merged_is_floating and (
        merged_type != models.RecurringType.expense
        or merged_frequency != models.RecurringFrequency.monthly
    ):
        raise HTTPException(
            status_code=422,
            detail="is_floating requires type=expense and frequency=monthly",
        )
    merged_pending_amount = updates.get("pending_amount", item.pending_amount)
    merged_pending_amount_effective_date = updates.get(
        "pending_amount_effective_date", item.pending_amount_effective_date
    )
    if (merged_pending_amount is None) != (merged_pending_amount_effective_date is None):
        raise HTTPException(
            status_code=422,
            detail="pending_amount and pending_amount_effective_date must both be set or both be None",
        )
    if "owner_id" in updates and updates["owner_id"] is not None:
        owned_or_404(db, models.HouseholdMember, updates["owner_id"], user.id, "Household member not found")
    # "Paused" only makes sense for a non-essential item -- if this update
    # flips is_essential back to True, clear any stale pause so the item
    # doesn't silently reappear "Paused" with a never-re-confirmed date if
    # it's later flipped back to non-essential.
    if updates.get("is_essential") is True:
        updates["contingency_paused_at"] = None
    merged_months = (updates["active_months"] if "active_months" in updates
                     else models.parse_active_months(item.active_months))
    _assert_season_fits(merged_frequency, updates.get("month_of_year", item.month_of_year), merged_months)
    if "active_months" in updates:
        updates["active_months"] = models.encode_active_months(updates["active_months"])
    for field, value in updates.items():
        setattr(item, field, value)
    db.commit()
    db.refresh(item)
    return item


@router.delete("/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_recurring(
    item_id: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    item = _get_or_404(db, user.id, item_id)
    item.is_active = False
    db.commit()


def _assert_season_fits(frequency, month_of_year, months) -> None:
    problem = models.season_conflict(frequency, month_of_year, months)
    if problem:
        raise HTTPException(status_code=422, detail=problem)


def _get_or_404(db: Session, user_id: int, item_id: int) -> models.RecurringItem:
    return owned_or_404(db, models.RecurringItem, item_id, user_id, "Recurring item not found")


def _assert_account_owned(db: Session, user_id: int, account_id: int) -> None:
    if not db.query(models.Account).filter(
        models.Account.id == account_id,
        models.Account.user_id == user_id,
    ).first():
        raise HTTPException(status_code=404, detail="Account not found")


@router.post("/{item_id}/skip", status_code=status.HTTP_201_CREATED)
def skip_month(
    item_id: int,
    body: schemas.RecurringSkipBody,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """Mark a floating item's occurrence 'not this month' -- excludes it from
    build_month_base's monthly_bills and build_forecast's day walk for that
    (year, month) only. Idempotent: creating a skip that already exists is a
    no-op, not an error, so a double-click or a retried request doesn't 409."""
    item = _get_or_404(db, user.id, item_id)
    # RecurringSkip is keyed on (item, year, month) with no day/occurrence
    # granularity -- unambiguous only for a floating monthly item, which has
    # exactly one occurrence a month. Skipping a weekly/biweekly item would
    # silently remove every occurrence that month instead of one, and a
    # non-floating item already has a fixed due date an override can target.
    if not item.is_floating or item.frequency != models.RecurringFrequency.monthly:
        raise HTTPException(
            status_code=400,
            detail="Only a floating monthly item can be skipped for a month",
        )
    existing = db.query(models.RecurringSkip).filter(
        models.RecurringSkip.recurring_item_id == item.id,
        models.RecurringSkip.year == body.year,
        models.RecurringSkip.month == body.month,
    ).first()
    if not existing:
        db.add(models.RecurringSkip(
            user_id=user.id, recurring_item_id=item.id,
            year=body.year, month=body.month,
        ))
        db.commit()
    return {"ok": True}


@router.delete("/{item_id}/skip", status_code=status.HTTP_204_NO_CONTENT)
def unskip_month(
    item_id: int,
    year: int,
    month: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    item = _get_or_404(db, user.id, item_id)
    db.query(models.RecurringSkip).filter(
        models.RecurringSkip.recurring_item_id == item.id,
        models.RecurringSkip.year == year,
        models.RecurringSkip.month == month,
    ).delete()
    db.commit()


@router.post("/{item_id}/contingency-pause", status_code=status.HTTP_201_CREATED)
def contingency_pause(
    item_id: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """Mark an item paused for a contingency scenario -- it stays in
    get_contingency's cut_list (so its monthly_equivalent is still visible)
    but with is_paused=True, for the frontend (Task 3) to render as already
    cut. An essential item can never be paused: it's the floor a scenario is
    built to protect, not something to cut."""
    item = _get_or_404(db, user.id, item_id)
    if item.is_essential:
        raise HTTPException(status_code=400, detail="Cannot pause an essential item")
    item.contingency_paused_at = datetime.utcnow()
    db.commit()
    return {"ok": True}


@router.delete("/{item_id}/contingency-pause", status_code=status.HTTP_204_NO_CONTENT)
def contingency_unpause(
    item_id: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    item = _get_or_404(db, user.id, item_id)
    item.contingency_paused_at = None
    db.commit()


@router.post("/{item_id}/link-pattern", response_model=schemas.RecurringLinkResult)
def link_pattern_to_item(
    item_id: int,
    body: schemas.RecurringLinkPattern,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """Point a detected bank descriptor at a recurring item that already exists.

    A suggestion is only ever "here is a repeating descriptor" -- accepting it
    created a SECOND recurring item even when the bill was already tracked
    under a friendlier name, because raw descriptors carry biller IDs that
    never match what a person typed. Linking instead does the two things that
    were being done by hand: it files matching transactions under the existing
    item, and it leaves a rule behind so future ones classify on arrival.

    The rule is only created when the target item has a category, since
    set_category with no category is a no-op that would look like it worked.
    """
    item = _get_or_404(db, user.id, item_id)
    pattern = body.pattern

    result = schemas.RecurringLinkResult(
        category_name=item.category.name if item.category_id and item.category else None,
    )

    if item.category_id:
        existing = db.query(models.TransactionRule).filter(
            models.TransactionRule.user_id == user.id,
            models.TransactionRule.pattern == pattern,
            models.TransactionRule.category_id == item.category_id,
        ).first()
        if existing:
            result.rule_id = existing.id
        else:
            rule = models.TransactionRule(
                user_id=user.id,
                name=f"Auto: {item.name}"[:128],
                field=models.RuleField(body.field),
                pattern_type=models.RulePatternType(body.pattern_type),
                pattern=pattern,
                action=models.RuleAction.set_category,
                category_id=item.category_id,
            )
            db.add(rule)
            db.flush()
            result.rule_id = rule.id
            result.rule_created = True

    if body.backfill:
        like = f"%{pattern}%"
        # Only rows not already claimed by a recurring item: re-pointing a
        # transaction that belongs to a different bill would corrupt that
        # bill's history rather than fix this one.
        checking = db.query(models.Transaction).filter(
            models.Transaction.user_id == user.id,
            models.Transaction.recurring_item_id.is_(None),
            models.Transaction.description.ilike(like),
        ).all()
        for txn in checking:
            txn.recurring_item_id = item.id
            if item.category_id:
                txn.category_id = item.category_id
        result.linked_checking = len(checking)

        # A card-linked item (card_id set) gets the same manual-teach
        # fallback the checking side already has above: claim unlinked
        # CreditCardTransaction rows by recurring_item_id, not just
        # category. CreditCardTransaction.recurring_item_id was added in an
        # earlier task of this plan -- this used to be a stale comment
        # claiming card rows had no such column at all, so the card side of
        # this endpoint only ever categorized, never linked. A checking-only
        # item (no card_id) has no card-side matcher counterpart to teach,
        # so it keeps the category-only behavior.
        if item.card_id is not None:
            card_rows = db.query(models.CreditCardTransaction).filter(
                models.CreditCardTransaction.user_id == user.id,
                models.CreditCardTransaction.recurring_item_id.is_(None),
                models.CreditCardTransaction.merchant.ilike(like),
            ).all()
            for txn in card_rows:
                txn.recurring_item_id = item.id
                if item.category_id:
                    txn.category_id = item.category_id
            result.linked_card = len(card_rows)
        elif item.category_id:
            card_rows = db.query(models.CreditCardTransaction).filter(
                models.CreditCardTransaction.user_id == user.id,
                models.CreditCardTransaction.category_id.is_(None),
                models.CreditCardTransaction.merchant.ilike(like),
            ).all()
            for txn in card_rows:
                txn.category_id = item.category_id
            result.linked_card = len(card_rows)

    db.commit()
    return result
