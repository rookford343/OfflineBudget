"""Amazon order-history import: context for card/checking charges only.
Nothing here touches budgets, forecasts or any transaction row."""
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend import models, schemas
from backend.dependencies import get_current_user, get_db
from backend.routers._shared import owned_or_404
from backend.services.amazon.match import _build_shipments, rematch
from backend.services.amazon.summary import ITEM_DATE, build_summary, month_bounds
from backend.services.amazon.parse import AmazonParseError, parse_export
from backend.services.amazon.retention import amazon_cutoff
from backend.services.amazon.types import apply_rule, assign_types, preview_rule, seed_default_rules, set_item_type

router = APIRouter(prefix="/amazon", tags=["amazon"])

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
SINCE_OVERLAP_DAYS = 30
MAX_SUMMARY_YEARS = 10


async def _read_bounded(file: UploadFile) -> bytes:
    """Read the upload in chunks, refusing past the cap without buffering it all."""
    buf = bytearray()
    while chunk := await file.read(1024 * 1024):
        buf += chunk
        if len(buf) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="File is too large (50 MB max)")
    return bytes(buf)


def _years_after(d: date, years: int) -> date:
    """The same day `years` later (Feb 29 -> Feb 28), capped at date.max."""
    if d.year + years > date.max.year:
        return date.max
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # Feb 29 into a non-leap year
        return d.replace(year=d.year + years, day=28)


def _member_or_404(db: Session, user_id: int, member_id: int) -> models.HouseholdMember:
    return owned_or_404(db, models.HouseholdMember, member_id, user_id, "Household member not found")


@router.post("/preview", response_model=schemas.AmazonPreviewOut)
async def preview_amazon(
    file: UploadFile = File(...),
    member_id: int = Form(...),
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    _member_or_404(db, user.id, member_id)
    content = await _read_bounded(file)
    try:
        parsed_items, parsed_refunds, meta = parse_export(content, file.filename or "")
    except AmazonParseError as e:
        raise HTTPException(status_code=422, detail=str(e))

    items = [
        schemas.AmazonItemIn(
            order_id=p.order_id, line_no=p.line_no, order_date=p.order_date, ship_date=p.ship_date,
            asin=p.asin, product_name=p.product_name, quantity=p.quantity, item_total=p.item_total,
            payment_last4=p.payment_last4, department=p.department,
            shipped_elsewhere=p.shipped_elsewhere,
        )
        for p in parsed_items
    ]
    refunds = [
        schemas.AmazonRefundIn(order_id=p.order_id, line_no=p.line_no, asin=p.asin, amount=p.amount,
                               refund_date=p.refund_date)
        for p in parsed_refunds
    ]
    keep_from = amazon_cutoff(date.today())
    too_old = sum(1 for i in items if i.order_date < keep_from) + sum(1 for r in refunds if r.refund_date < keep_from)
    items = [i for i in items if i.order_date >= keep_from]
    refunds = [r for r in refunds if r.refund_date >= keep_from]
    existing = {
        (o, n)
        for o, n in db.query(models.AmazonOrderItem.order_id, models.AmazonOrderItem.line_no).filter(
            models.AmazonOrderItem.user_id == user.id, models.AmazonOrderItem.member_id == member_id,
        )
    }
    existing_items = sum(1 for i in items if (i.order_id, i.line_no) in existing)
    dates = [i.order_date for i in items]
    return schemas.AmazonPreviewOut(
        file_kind=meta.file_kind,
        items=items,
        refunds=refunds,
        stats=schemas.AmazonPreviewStats(
            orders=len({i.order_id for i in items}),
            items=len(items),
            refunds=len(refunds),
            new_items=len(items) - existing_items,
            existing_items=existing_items,
            first_date=min(dates) if dates else None,
            last_date=max(dates) if dates else None,
            total=sum((i.item_total for i in items), Decimal(0)),
            skipped=meta.rows_skipped,
            too_old=too_old,
        ),
    )


def _import_out(imp: models.AmazonImport, member_name: str, items: list[models.AmazonOrderItem]) -> schemas.AmazonImportOut:
    ships = _build_shipments(items)
    matched = sum(1 for s in ships if any(i.matched_card_txn_id or i.matched_txn_id for i in s.items))
    return schemas.AmazonImportOut(
        id=imp.id, member_id=imp.member_id, member_name=member_name, imported_at=imp.imported_at,
        rows_added=imp.rows_added, rows_updated=imp.rows_updated, rows_skipped=imp.rows_skipped,
        matched_shipments=matched, unmatched_shipments=len(ships) - matched,
    )


@router.post("/confirm", response_model=schemas.AmazonImportOut)
def confirm_amazon(
    body: schemas.AmazonConfirmIn,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    member = _member_or_404(db, user.id, body.member_id)
    first_import = db.query(models.AmazonImport).filter(models.AmazonImport.user_id == user.id).first() is None
    if first_import:
        seed_default_rules(db, user.id)

    cutoff = body.since - timedelta(days=SINCE_OVERLAP_DAYS) if body.since else None
    # Older than the retention window is never stored, whatever the client posts.
    keep_from = amazon_cutoff(date.today())
    body_items = [it for it in body.items if it.order_date >= keep_from]
    body_refunds = [r for r in body.refunds if r.refund_date >= keep_from]
    existing = {
        (i.order_id, i.line_no): i
        for i in db.query(models.AmazonOrderItem).filter(
            models.AmazonOrderItem.user_id == user.id, models.AmazonOrderItem.member_id == member.id,
        )
    }
    existing_refunds = {
        (r.order_id, r.line_no)
        for r in db.query(models.AmazonRefund).filter(
            models.AmazonRefund.user_id == user.id, models.AmazonRefund.member_id == member.id,
        )
    }

    imp = models.AmazonImport(
        user_id=user.id, member_id=member.id, file_kind=body.file_kind,
        rows_read=len(body_items), rows_added=0, rows_updated=0, rows_skipped=0,
    )
    db.add(imp)
    db.flush()

    # A line still unshipped from an earlier import that this file's copy of
    # the same order no longer has was cancelled (the parser drops cancelled
    # lines): remove it so it stops counting as spend. Shipped lines are kept.
    file_keys = {(it.order_id, it.line_no) for it in body_items}
    file_orders = {order_id for order_id, _ in file_keys}
    for key, row in list(existing.items()):
        if row.ship_date is None and key[0] in file_orders and key not in file_keys:
            db.delete(row)
            del existing[key]

    added: list[models.AmazonOrderItem] = []
    updated = skipped = 0
    seen: set[tuple[str, int]] = set()
    for it in body_items:
        key = (it.order_id, it.line_no)
        if (cutoff and it.order_date < cutoff) or key in seen:
            skipped += 1
            continue
        seen.add(key)
        row = existing.get(key)
        if row is None:
            row = models.AmazonOrderItem(
                user_id=user.id, member_id=member.id, import_id=imp.id,
                order_id=it.order_id, line_no=it.line_no, order_date=it.order_date,
                ship_date=it.ship_date, asin=it.asin, product_name=it.product_name,
                quantity=it.quantity, item_total=it.item_total, payment_last4=it.payment_last4,
                department=it.department, shipped_elsewhere=bool(it.shipped_elsewhere),
            )
            db.add(row)
            added.append(row)
        elif row.ship_date is None and it.ship_date is not None:
            row.ship_date = it.ship_date
            row.asin = it.asin
            row.item_total = it.item_total
            row.department = it.department
            if it.shipped_elsewhere is not None:
                row.shipped_elsewhere = it.shipped_elsewhere
            updated += 1
        elif it.shipped_elsewhere is not None and row.shipped_elsewhere != it.shipped_elsewhere:
            # Re-import of an already-stored line: pick up gift detection.
            row.shipped_elsewhere = it.shipped_elsewhere
            updated += 1
        else:
            skipped += 1

    for r in body_refunds:
        if (r.order_id, r.line_no) in existing_refunds:
            skipped += 1
            continue
        existing_refunds.add((r.order_id, r.line_no))
        db.add(models.AmazonRefund(
            user_id=user.id, member_id=member.id, import_id=imp.id, order_id=r.order_id,
            line_no=r.line_no, asin=r.asin or "", amount=r.amount, refund_date=r.refund_date,
        ))

    imp.rows_added, imp.rows_updated, imp.rows_skipped = len(added), updated, skipped
    try:
        db.flush()
        # New lines, plus any still-untyped existing line this file mentions
        # (a re-import may now know it shipped elsewhere).
        retype = added + [r for k, r in existing.items() if k in file_keys and r.item_category_id is None]
        assign_types(db, user.id, retype)
        db.commit()
    except IntegrityError:
        # Another confirm of the same orders (a double submit) got there first.
        db.rollback()
        raise HTTPException(status_code=409, detail="These orders were already imported; refresh and try again")
    stats = rematch(db, user.id, member.id)
    db.refresh(imp)
    return _import_out(imp, member.name, []).model_copy(update={
        "matched_shipments": stats.matched_shipments,
        "unmatched_shipments": stats.unmatched_shipments,
    })


@router.get("/imports", response_model=list[schemas.AmazonImportOut])
def list_imports(
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    imports = (
        db.query(models.AmazonImport)
        .filter(models.AmazonImport.user_id == user.id)
        .order_by(models.AmazonImport.imported_at.desc(), models.AmazonImport.id.desc())
        .all()
    )
    names = {m.id: m.name for m in db.query(models.HouseholdMember).filter(models.HouseholdMember.user_id == user.id)}
    by_import: dict[int, list[models.AmazonOrderItem]] = {}
    for i in db.query(models.AmazonOrderItem).filter(models.AmazonOrderItem.user_id == user.id):
        by_import.setdefault(i.import_id, []).append(i)
    return [_import_out(imp, names.get(imp.member_id, ""), by_import.get(imp.id, [])) for imp in imports]


def _import_or_404(db: Session, user_id: int, import_id: int) -> models.AmazonImport:
    return owned_or_404(db, models.AmazonImport, import_id, user_id, "Import not found")


@router.patch("/imports/{import_id}", response_model=schemas.AmazonImportOut)
def reassign_import(
    import_id: int,
    body: schemas.AmazonImportReassign,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    imp = _import_or_404(db, user.id, import_id)
    member = _member_or_404(db, user.id, body.member_id)
    imp.member_id = member.id
    for model in (models.AmazonOrderItem, models.AmazonRefund):
        db.query(model).filter(model.import_id == imp.id, model.user_id == user.id).update(
            {model.member_id: member.id}, synchronize_session=False
        )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="That person already has some of these orders")
    rematch(db, user.id)
    db.refresh(imp)
    items = db.query(models.AmazonOrderItem).filter(models.AmazonOrderItem.import_id == imp.id).all()
    return _import_out(imp, member.name, items)


@router.delete("/imports/{import_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_import(
    import_id: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    imp = _import_or_404(db, user.id, import_id)
    db.delete(imp)
    db.commit()
    rematch(db, user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/rematch")
def rematch_all(
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    stats = rematch(db, user.id)
    return {
        "matched_shipments": stats.matched_shipments,
        "unmatched_shipments": stats.unmatched_shipments,
        "matched_refunds": stats.matched_refunds,
    }


@router.patch("/items/{item_id}", response_model=schemas.AmazonItemTypeOut)
def set_type(
    item_id: int,
    body: schemas.AmazonItemTypeIn,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    try:
        changed = set_item_type(db, user.id, item_id, body.category_id, body.remember)
    except LookupError:
        raise HTTPException(status_code=404, detail="Not found")
    return schemas.AmazonItemTypeOut(changed=changed)


@router.get("/rules", response_model=list[schemas.AmazonRuleOut])
def list_rules(
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    return (
        db.query(models.AmazonTypeRule)
        .filter(models.AmazonTypeRule.user_id == user.id)
        .order_by(models.AmazonTypeRule.keyword)
        .all()
    )


@router.post("/rules", response_model=schemas.AmazonRuleOut, status_code=status.HTTP_201_CREATED)
def create_rule(
    body: schemas.AmazonRuleIn,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    owned_or_404(db, models.Category, body.category_id, user.id, "Category not found")
    rule = models.AmazonTypeRule(user_id=user.id, keyword=body.keyword, category_id=body.category_id)
    db.add(rule)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A rule for that keyword already exists")
    db.refresh(rule)
    return rule


@router.delete("/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_rule(
    rule_id: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    rule = owned_or_404(db, models.AmazonTypeRule, rule_id, user.id, "Rule not found")
    db.delete(rule)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/rules/{rule_id}/preview", response_model=schemas.AmazonRulePreviewOut)
def preview_rule_matches(
    rule_id: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    rule = owned_or_404(db, models.AmazonTypeRule, rule_id, user.id, "Rule not found")
    untyped, typed = preview_rule(db, user.id, rule)
    return schemas.AmazonRulePreviewOut(untyped_matches=untyped, typed_matches=typed)


@router.post("/rules/{rule_id}/apply", response_model=schemas.AmazonRuleApplyOut)
def apply_rule_to_items(
    rule_id: int,
    include_typed: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    rule = owned_or_404(db, models.AmazonTypeRule, rule_id, user.id, "Rule not found")
    matched, changed = apply_rule(db, user.id, rule, include_typed)
    return schemas.AmazonRuleApplyOut(matched=matched, changed=changed)


@router.get("/last-import", response_model=schemas.AmazonLastImportOut)
def last_import(
    member_id: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    _member_or_404(db, user.id, member_id)
    latest: Optional[date] = (
        db.query(models.AmazonOrderItem.order_date)
        .filter(models.AmazonOrderItem.user_id == user.id, models.AmazonOrderItem.member_id == member_id)
        .order_by(models.AmazonOrderItem.order_date.desc())
        .limit(1)
        .scalar()
    )
    return schemas.AmazonLastImportOut(order_date=latest)


@router.get("/summary", response_model=schemas.AmazonSummaryOut)
def amazon_summary(
    start: date = Query(...),
    end: date = Query(...),
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    if end < start:
        raise HTTPException(status_code=422, detail="end must not be before start")
    if end > _years_after(start, MAX_SUMMARY_YEARS):
        raise HTTPException(status_code=422, detail=f"Range can't be longer than {MAX_SUMMARY_YEARS} years")
    return build_summary(db, user.id, start, end)


UNTYPED_LIMIT = 1000


def _item_out(i: models.AmazonOrderItem, member_name: str, category_name: Optional[str]) -> schemas.AmazonItemOut:
    return schemas.AmazonItemOut(
        id=i.id, member_name=member_name, order_date=i.order_date, charge_date=i.charge_date,
        product_name=i.product_name, quantity=i.quantity, item_total=i.item_total,
        category_id=i.item_category_id, category_name=category_name, asin=i.asin, department=i.department,
        shipped_elsewhere=i.shipped_elsewhere,
    )


def _untyped_query(db: Session, user_id: int, member_id: Optional[int], *cols):
    if member_id is not None:
        _member_or_404(db, user_id, member_id)
    q = db.query(*cols).filter(
        models.AmazonOrderItem.user_id == user_id, models.AmazonOrderItem.item_category_id.is_(None))
    if member_id is not None:
        q = q.filter(models.AmazonOrderItem.member_id == member_id)
    return q


@router.get("/items/untyped/count", response_model=schemas.AmazonUntypedCountOut)
def count_untyped_items(
    member_id: Optional[int] = None,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    n = _untyped_query(db, user.id, member_id, func.count(models.AmazonOrderItem.id)).scalar()
    return schemas.AmazonUntypedCountOut(count=n or 0)


@router.get("/items/untyped", response_model=list[schemas.AmazonItemOut])
def list_untyped_items(
    sort: Literal["amount", "date", "name"] = "amount",
    member_id: Optional[int] = None,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    q = _untyped_query(db, user.id, member_id, models.AmazonOrderItem, models.HouseholdMember.name).join(
        models.HouseholdMember, models.HouseholdMember.id == models.AmazonOrderItem.member_id)
    order = {
        "amount": models.AmazonOrderItem.item_total.desc(),
        "date": ITEM_DATE.desc(),
        "name": func.lower(models.AmazonOrderItem.product_name),
    }[sort]
    rows = q.order_by(order, models.AmazonOrderItem.id).limit(UNTYPED_LIMIT).all()
    return [_item_out(i, mname, None) for i, mname in rows]


@router.get("/items", response_model=list[schemas.AmazonItemOut])
def list_items(
    month: str = Query(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    member_id: Optional[int] = None,
    category_id: Optional[int] = None,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    if member_id is not None:
        _member_or_404(db, user.id, member_id)
    if category_id is not None:
        owned_or_404(db, models.Category, category_id, user.id, "Category not found")
    first, last = month_bounds(month)
    q = (
        db.query(models.AmazonOrderItem, models.HouseholdMember.name, models.Category.name)
        .join(models.HouseholdMember, models.HouseholdMember.id == models.AmazonOrderItem.member_id)
        .outerjoin(models.Category, models.Category.id == models.AmazonOrderItem.item_category_id)
        .filter(models.AmazonOrderItem.user_id == user.id, ITEM_DATE >= first, ITEM_DATE <= last)
    )
    if member_id is not None:
        q = q.filter(models.AmazonOrderItem.member_id == member_id)
    if category_id is not None:
        q = q.filter(models.AmazonOrderItem.item_category_id == category_id)
    rows = q.order_by(models.AmazonOrderItem.item_total.desc(), models.AmazonOrderItem.id).limit(500).all()
    return [_item_out(i, mname, cname) for i, mname, cname in rows]
