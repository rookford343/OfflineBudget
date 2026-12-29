"""Amazon spending summary: per-month totals, per-person and per-type splits,
and how much of the Amazon card/checking charges the imported orders explain.

Context only: read-only, never touches a transaction row."""
from calendar import monthrange
from datetime import date
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend import models, schemas
from backend.services.amazon.match import amazon_charges
from backend.services.spending_figures import monthly_averages

ZERO = Decimal(0)
UNCATEGORIZED = "Uncategorized"

# The month an item belongs to: when it was charged, else shipped, else ordered.
ITEM_DATE = func.coalesce(
    models.AmazonOrderItem.charge_date, models.AmazonOrderItem.ship_date, models.AmazonOrderItem.order_date,
)


def month_bounds(month: str) -> tuple[date, date]:
    """First and last day of a "YYYY-MM" month; ValueError if malformed."""
    year, mon = (int(p) for p in month.split("-"))
    return date(year, mon, 1), date(year, mon, monthrange(year, mon)[1])


def _month_key(d: date) -> str:
    return d.strftime("%Y-%m")


def _full_months(start: date, end: date, today: date) -> list[str]:
    """Months wholly inside [start, end] that aren't after today's month."""
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month) and (y, m) <= (today.year, today.month):
        first, last = month_bounds(f"{y:04d}-{m:02d}")
        if start <= first and last <= end:
            out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _coverage(db: Session, user_id: int, start: date, end: date) -> schemas.AmazonCoverage:
    charges = [c for c in amazon_charges(db, user_id, start, end) if c.amount > 0]
    matched_card = {
        i for (i,) in db.query(models.AmazonOrderItem.matched_card_txn_id).filter(
            models.AmazonOrderItem.user_id == user_id, models.AmazonOrderItem.matched_card_txn_id.isnot(None))
    }
    matched_checking = {
        i for (i,) in db.query(models.AmazonOrderItem.matched_txn_id).filter(
            models.AmazonOrderItem.user_id == user_id, models.AmazonOrderItem.matched_txn_id.isnot(None))
    }
    total = sum((c.amount for c in charges), ZERO)
    explained = ZERO
    unmatched = []
    for c in sorted(charges, key=lambda c: (c.date, c.kind, c.id)):
        if c.id in (matched_card if c.kind == "card" else matched_checking):
            explained += c.amount
            continue
        if c.kind == "card":
            row = db.get(models.CreditCardTransaction, c.id)
            desc = (row.merchant or row.description or "") if row else ""
        else:
            row = db.get(models.Transaction, c.id)
            desc = row.description if row else ""
        unmatched.append(schemas.AmazonUnmatchedCharge(
            kind=c.kind, id=c.id, date=c.date, amount=c.amount, description=desc))
    percent = (explained / total * 100).quantize(Decimal("0.1")) if total > 0 else ZERO
    return schemas.AmazonCoverage(
        amazon_charges_total=total, explained_total=explained, percent=percent, unmatched=unmatched)


WANTS = "wants"


def _wants_ids(cats: dict[int, models.Category]) -> set[int]:
    """Ids of the top-level category named "Wants" and everything beneath it."""
    ids = {c.id for c in cats.values() if c.parent_id is None and c.name.strip().lower() == WANTS}
    grew = True
    while grew:
        more = {c.id for c in cats.values() if c.parent_id in ids and c.id not in ids}
        grew = bool(more)
        ids |= more
    return ids


def build_summary(
    db: Session, user_id: int, start: date, end: date, today: date | None = None,
) -> schemas.AmazonSummaryOut:
    today = today or date.today()
    members = {m.id: m.name for m in db.query(models.HouseholdMember).filter(models.HouseholdMember.user_id == user_id)}
    cats = {c.id: c for c in db.query(models.Category).filter(models.Category.user_id == user_id)}

    items = (
        db.query(models.AmazonOrderItem, ITEM_DATE)
        .filter(models.AmazonOrderItem.user_id == user_id, ITEM_DATE >= start, ITEM_DATE <= end)
        .all()
    )
    refunds = (
        db.query(models.AmazonRefund)
        .filter(models.AmazonRefund.user_id == user_id,
                models.AmazonRefund.refund_date >= start, models.AmazonRefund.refund_date <= end)
        .all()
    )
    # A refund is typed like the item it refunds (same order + ASIN). Real
    # refunds carry no ASIN, so failing that it takes its order's type when
    # every item in the order shares one; otherwise Uncategorized.
    refund_cat: dict[tuple[int, str, str], int | None] = {}
    order_cats: dict[tuple[int, str], set[int | None]] = {}
    if refunds:
        for it in db.query(models.AmazonOrderItem).filter(
            models.AmazonOrderItem.user_id == user_id,
            models.AmazonOrderItem.order_id.in_({r.order_id for r in refunds}),
        ):
            refund_cat.setdefault((it.member_id, it.order_id, it.asin or ""), it.item_category_id)
            order_cats.setdefault((it.member_id, it.order_id), set()).add(it.item_category_id)

    def refund_type(r: models.AmazonRefund) -> int | None:
        key = (r.member_id, r.order_id, r.asin or "")
        if key in refund_cat:
            return refund_cat[key]
        cats_in_order = order_cats.get((r.member_id, r.order_id), set())
        return next(iter(cats_in_order)) if len(cats_in_order) == 1 else None

    by_member: dict[str, dict[int, Decimal]] = {}
    by_type: dict[str, dict[int | None, Decimal]] = {}
    refunded: dict[str, Decimal] = {}

    def add(month: str, member_id: int, cat_id: int | None, amount: Decimal) -> None:
        mm = by_member.setdefault(month, {})
        mm[member_id] = mm.get(member_id, ZERO) + amount
        tt = by_type.setdefault(month, {})
        tt[cat_id] = tt.get(cat_id, ZERO) + amount

    for it, when in items:
        add(_month_key(when), it.member_id, it.item_category_id, Decimal(it.item_total))
    for r in refunds:
        month = _month_key(r.refund_date)
        amount = Decimal(r.amount)
        add(month, r.member_id, refund_type(r), -amount)
        refunded[month] = refunded.get(month, ZERO) + amount

    def type_row(cat_id: int | None, total: Decimal) -> schemas.AmazonTypeMonth:
        cat = cats.get(cat_id) if cat_id is not None else None
        return schemas.AmazonTypeMonth(
            category_id=cat.id if cat else None, name=cat.name if cat else UNCATEGORIZED,
            color=cat.color if cat else None, total=total)

    wants = _wants_ids(cats)
    months = []
    for month in sorted(by_member):
        mm, tt = by_member[month], by_type[month]
        months.append(schemas.AmazonSummaryMonth(
            month=month,
            wants_total=sum((t for cid, t in tt.items() if cid in wants), ZERO),
            total=sum(mm.values(), ZERO),
            refunds=refunded.get(month, ZERO),
            by_member=[schemas.AmazonMemberMonth(member_id=mid, name=members.get(mid, ""), total=t)
                       for mid, t in sorted(mm.items(), key=lambda kv: -kv[1])],
            by_type=[type_row(cid, t) for cid, t in sorted(tt.items(), key=lambda kv: -kv[1])],
        ))

    # Per-person average over the full months in the range up to today (a
    # month with nothing counts as $0; the running month is left out by the
    # Spending page's averaging helper, reused here).
    averages = monthly_averages(
        {m: {mid: by_member.get(m, {}).get(mid, ZERO) for mid in members}
         for m in _full_months(start, end, today)},
        _month_key(today),
    )
    wants_by_month = {
        m: sum((t for cid, t in by_type.get(m, {}).items() if cid in wants), ZERO) for m in by_type
    }
    wants_avg = monthly_averages(
        {m: {0: wants_by_month.get(m, ZERO)} for m in _full_months(start, end, today)}, _month_key(today),
    )
    last_import = {
        mid: at for mid, at in db.query(models.AmazonImport.member_id, func.max(models.AmazonImport.imported_at))
        .filter(models.AmazonImport.user_id == user_id).group_by(models.AmazonImport.member_id)
    }
    member_out = []
    for mid, name in sorted(members.items(), key=lambda kv: kv[1].lower()):
        at = last_import.get(mid)
        member_out.append(schemas.AmazonSummaryMember(
            member_id=mid, name=name,
            total=sum((by_member[m].get(mid, ZERO) for m in by_member), ZERO),
            monthly_average=averages[mid] if averages is not None else None,
            last_import_date=at.date() if at else None,
        ))
    return schemas.AmazonSummaryOut(
        months=months, members=member_out, coverage=_coverage(db, user_id, start, end),
        wants_total=sum(wants_by_month.values(), ZERO) if wants else None,
        wants_monthly_average=wants_avg[0] if wants and wants_avg is not None else None,
    )
