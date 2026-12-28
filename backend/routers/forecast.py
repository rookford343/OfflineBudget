import logging
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session
from backend import models
from backend import schemas
from backend.dependencies import get_db, get_current_user
from backend.services import scenario_service
from backend.services.forecast_engine import build_forecast, build_quarters, find_transfer_signal, suggest_rule_transfer, suggest_transfer
from backend.services.cushion import cushion_for
from backend.services.savings_series import combined_savings_balances
from backend.services.forecast_walk import checkpoint_delta, standard_walk, walk_from, walk_risk
from backend.services.reconciliation_helper import compute_reconciliation

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/forecast", tags=["forecast"])


def _today() -> date:
    # Indirection so tests can pin "today" without patching the date class.
    return date.today()


@router.get("", response_model=list[schemas.ForecastEntry])
def get_forecast(
    account_id: int,
    start: date = Query(...),
    end: date = Query(...),
    include_auto_transfers: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    # include_auto_transfers previews the Checking level rule's top-ups and
    # sweeps; every other reader leaves them out until a transfer is accepted.
    # Custom walk: the client asks for any range (a calendar month, last
    # month). build_forecast gives the standard walk's balances from its
    # horizon on, whatever the start.
    return build_forecast(
        db, user.id, account_id, start, end,
        apply_buffer_transfers=include_auto_transfers,
    )


@router.get("/baseline", response_model=schemas.ForecastBaselineOut)
def get_forecast_baseline(
    account_id: int,
    year: int,
    month: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """The month's forecast as saved at the start of the month (see
    services/forecast_baseline.py). Only the current month can be created,
    and only in its first week; anything else is read-only."""
    from backend.services.forecast_baseline import ensure_month_baseline, get_month_baseline, baseline_points
    if not db.query(models.Account).filter(
        models.Account.id == account_id, models.Account.user_id == user.id,
    ).first():
        raise HTTPException(status_code=404, detail="Account not found")

    today = _today()
    if (year, month) == (today.year, today.month):
        try:
            row = ensure_month_baseline(db, user.id, account_id, today)
        except Exception:
            db.rollback()
            logger.exception("Could not save forecast baseline for account %s", account_id)
            raise HTTPException(status_code=503, detail="Forecast baseline unavailable")
    else:
        row = get_month_baseline(db, user.id, account_id, year, month)

    points = baseline_points(row)
    if row is None or points is None or row.taken_on is None:
        raise HTTPException(status_code=404, detail="No forecast baseline for this month")
    return schemas.ForecastBaselineOut(year=row.year, month=row.month, taken_on=row.taken_on, points=points)


@router.get("/balance-flow", response_model=schemas.BalanceFlowOut)
def get_balance_flow(
    account_id: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """Month-to-date change and drift from the saved forecast (Dashboard Balance Flow)."""
    from backend.services.forecast_baseline import balance_flow_figures
    _owned_account(db, user, account_id, must_be_active=False)
    return balance_flow_figures(db, user.id, account_id, _today())


@router.get("/risk", response_model=schemas.ForecastRisk)
def get_forecast_risk(
    account_id: int,
    days: int = Query(default=90, ge=1, le=730),
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    threshold = cushion_for(user)
    start = _today()
    end = start + timedelta(days=days)
    walk = standard_walk(db, user.id, account_id, start, end)
    entries = walk_from(walk, start)
    risk, status = walk_risk(db, user.id, walk, start, threshold)
    transfer = find_transfer_signal(entries)
    suggestion = (
        suggest_rule_transfer(db, user, account_id, start, end)
        or suggest_transfer(db, user, account_id, risk, entries)
    )
    active_rule = db.query(models.BufferTransferRule).filter(
        models.BufferTransferRule.user_id == user.id,
        models.BufferTransferRule.to_account_id == account_id,
        models.BufferTransferRule.is_active == True,
    ).first()
    return schemas.ForecastRisk(
        at_risk=risk["at_risk"],
        date=risk["date"],
        amount=risk["amount"],
        threshold=risk["threshold"],
        status=status,
        transfer_triggered=transfer["triggered"],
        transfer_date=transfer["date"],
        transfer_amount=transfer["amount"],
        transfer_from=transfer["from_name"],
        action_threshold=active_rule.action_threshold if active_rule else None,
        suggested_transfer_amount=suggestion["amount"],
        suggested_transfer_date=suggestion["date"],
        suggested_transfer_from_account_id=suggestion["from_account_id"],
        suggested_transfer_already_planned=suggestion["already_planned"],
    )


# ── "Keep checking at the right level" ──────────────────────────────────────
# One BufferTransferRule per to_account: the top-up, plus the optional sweep
# (forecast_engine._compute_transfer_schedules). Uses backend.dependencies'
# get_db -- the same session get_current_user came from.

def _owned_account(db: Session, user: models.User, account_id: int, *, must_be_active: bool) -> models.Account:
    account = db.query(models.Account).filter(
        models.Account.id == account_id, models.Account.user_id == user.id,
    ).first()
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found")
    if must_be_active and not account.is_active:
        raise HTTPException(status_code=422, detail="Account is not active")
    return account


def _checking_level_rule(db: Session, user_id: int, to_account_id: int) -> models.BufferTransferRule | None:
    # Lowest id first: if older data ever left two rules on one account, the
    # settings screen always reads and edits the same one.
    return db.query(models.BufferTransferRule).filter(
        models.BufferTransferRule.user_id == user_id,
        models.BufferTransferRule.to_account_id == to_account_id,
    ).order_by(models.BufferTransferRule.id).first()


@router.get("/checking-level", response_model=schemas.CheckingLevelOut | None)
def get_checking_level(
    account_id: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    # Read-only: a View Only login may call GET, so it must never write.
    _owned_account(db, user, account_id, must_be_active=False)
    return _checking_level_rule(db, user.id, account_id)


@router.put("/checking-level", response_model=schemas.CheckingLevelOut)
def put_checking_level(
    body: schemas.CheckingLevelIn,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    # Ownership first (404) for every account named, before any 422 on an
    # inactive one, so another user's account is never distinguishable.
    named = [body.from_account_id, body.to_account_id]
    if body.sweep_to_account_id is not None:
        named.append(body.sweep_to_account_id)
    for account_id in named:
        _owned_account(db, user, account_id, must_be_active=False)
    for account_id in named:
        _owned_account(db, user, account_id, must_be_active=True)

    rule = _checking_level_rule(db, user.id, body.to_account_id)
    if rule is None:
        rule = models.BufferTransferRule(user_id=user.id, to_account_id=body.to_account_id)
        db.add(rule)
    rule.from_account_id = body.from_account_id
    rule.action_threshold = body.action_threshold
    rule.target_floor = body.target_floor
    rule.increment = body.increment
    rule.check_day = body.check_day
    rule.is_active = body.is_active
    rule.sweep_ceiling = body.sweep_ceiling
    rule.sweep_to_account_id = body.sweep_to_account_id if body.sweep_ceiling is not None else None
    db.commit()
    db.refresh(rule)
    return rule


def _attach_quarter_checkpoints(
    quarters: list[schemas.QuarterSummary],
    db: Session,
    user_id: int,
    account_id: int,
) -> list[schemas.QuarterSummary]:
    """Look up a ForecastDayCheckpoint near each quarter's last day and attach it."""
    if not quarters:
        return quarters
    min_year = min(q.year for q in quarters)
    max_year = max(q.year for q in quarters)
    start_range = date(min_year, 1, 1)
    end_range = date(max_year, 12, 31)

    checkpoints = db.query(models.ForecastDayCheckpoint).filter(
        models.ForecastDayCheckpoint.user_id == user_id,
        models.ForecastDayCheckpoint.account_id == account_id,
        models.ForecastDayCheckpoint.date >= start_range,
        models.ForecastDayCheckpoint.date <= end_range,
    ).all()
    cp_by_date: dict[date, Decimal] = {cp.date: cp.actual_balance for cp in checkpoints}

    updated: list[schemas.QuarterSummary] = []
    for q in quarters:
        end_month = q.quarter * 3
        end_day = monthrange(q.year, end_month)[1]
        q_end = date(q.year, end_month, end_day)
        # Find nearest checkpoint on or within 7 days before quarter end
        candidates = [
            (abs((d - q_end).days), v)
            for d, v in cp_by_date.items()
            if q_end - timedelta(days=7) <= d <= q_end
        ]
        checkpoint_val = min(candidates, key=lambda x: x[0])[1] if candidates else None
        delta = checkpoint_delta(checkpoint_val, q.close_balance)
        updated.append(q.model_copy(update={
            "quarter_end_checkpoint": checkpoint_val,
            "checkpoint_delta": delta,
            "checkpoint_conflict": delta is not None and abs(delta) > 1,
        }))
    return updated


@router.get("/quarters", response_model=list[schemas.QuarterSummary])
def get_quarters(
    account_id: int,
    year: int = Query(default=date.today().year),
    include_auto_transfers: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    quarters = build_quarters(
        db, user.id, account_id, year, apply_buffer_transfers=include_auto_transfers,
    )
    return _attach_quarter_checkpoints(quarters, db, user.id, account_id)


@router.get("/combined-savings", response_model=list[schemas.CombinedSavingsDay])
def get_combined_savings(
    year: int = Query(default=date.today().year),
    years: int = Query(default=1, ge=1, le=5),
    include_auto_transfers: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """Every active savings account's projected balance added up per day, for
    the Forecast chart's savings bars (same walks as /quarters and /multi-year)."""
    return [
        schemas.CombinedSavingsDay(date=d, balance=b)
        for d, b in combined_savings_balances(db, user.id, year, years, include_auto_transfers)
    ]


@router.get("/multi-year", response_model=list[schemas.QuarterSummary])
def get_multi_year(
    account_id: int,
    start_year: int = Query(default=date.today().year),
    years: int = Query(default=3, ge=1, le=5),
    include_auto_transfers: bool = False,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    # Custom walk: starts Jan 1 for the year views' history; from the walk
    # horizon on it matches the standard walk.
    # One walk across the whole span, sliced per year. Building each year
    # independently re-derived its opening balance and produced a step between
    # December and January; a shared walk cannot disagree with itself.
    span = build_forecast(
        db, user.id, account_id,
        date(start_year, 1, 1), date(start_year + years - 1, 12, 31),
        apply_buffer_transfers=include_auto_transfers,
    )
    all_quarters: list[schemas.QuarterSummary] = []
    for y in range(start_year, start_year + years):
        all_quarters.extend(build_quarters(db, user.id, account_id, y, precomputed_days=span))
    return _attach_quarter_checkpoints(all_quarters, db, user.id, account_id)


@router.get("/monthly-summary", response_model=schemas.MonthlyForecastSummary)
def get_monthly_summary(
    account_id: int,
    year: int,
    month: int,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    end_day = monthrange(year, month)[1]
    end = date(year, month, end_day)

    # Custom walk: starts Jan 1 for the month's history; from the walk
    # horizon on it matches the standard walk.
    # Always recompute from Jan 1 so monthly balances chain correctly.
    # Snapshots were removed to avoid serving stale forecasts after engine or data changes.
    year_start = date(year, 1, 1)
    entries = build_forecast(db, user.id, account_id, year_start, end)
    month_entries = [e for e in entries if e.date.year == year and e.date.month == month]
    if month_entries:
        forecasted_open = month_entries[0].projected_balance - sum(
            t.amount for t in month_entries[0].transactions
        )
        forecasted_close = month_entries[-1].projected_balance
    else:
        forecasted_open = Decimal("0")
        forecasted_close = Decimal("0")

    # Actual close: nearest ForecastDayCheckpoint within 7 days before month-end
    actual_close: Decimal | None = None
    checkpoints = db.query(models.ForecastDayCheckpoint).filter(
        models.ForecastDayCheckpoint.user_id == user.id,
        models.ForecastDayCheckpoint.account_id == account_id,
        models.ForecastDayCheckpoint.date >= end - timedelta(days=7),
        models.ForecastDayCheckpoint.date <= end,
    ).all()
    if checkpoints:
        closest = min(checkpoints, key=lambda c: abs((c.date - end).days))
        actual_close = closest.actual_balance

    delta = (actual_close - forecasted_close) if actual_close is not None else None

    reconcile = compute_reconciliation(db, user.id, account_id, year, month)

    return schemas.MonthlyForecastSummary(
        account_id=account_id,
        year=year,
        month=month,
        forecasted_open=forecasted_open,
        forecasted_close=forecasted_close,
        snapshot_taken_at=None,
        actual_close=actual_close,
        delta=delta,
        reconcile=reconcile,
    )


class ScenarioForecastRequest(BaseModel):
    account_id: int
    year: int
    # Kept for the existing Forecast page, which assembles overrides itself
    # from the scenario it has already loaded (Forecast.tsx:343-354).
    overrides: list[dict[str, Any]] = []
    # Preferred: let the server resolve the scenario, which is the only side
    # that can build a proposal's transient objects, and the only side that
    # knows a committed scenario resolves to nothing.
    scenario_id: int | None = None
    # Preview the Checking level rule's top-ups, same as the baseline line.
    include_auto_transfers: bool = False


@router.post("/quarters-scenario", response_model=list[schemas.QuarterSummary])
def get_quarters_with_scenario(
    body: ScenarioForecastRequest,
    db: Session = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    overrides = body.overrides
    proposal = None
    if body.scenario_id is not None:
        resolved = scenario_service.resolve_scenario(db, user.id, body.scenario_id)
        if resolved is None:
            raise HTTPException(404, "Scenario not found")
        resolved_overrides, proposal = resolved
        # A scenario_id supersedes a client-supplied override list: mixing the
        # two would apply the same delta twice when the client sent both.
        overrides = resolved_overrides
    return build_quarters(
        db, user.id, body.account_id, body.year,
        overrides=overrides, proposal=proposal,
        apply_buffer_transfers=body.include_auto_transfers,
    )
