"""The standard forecast walk every consumer reads.

One start date and one flag rule, so the Forecast tab, the Dashboard's lows,
the risk banner, the weekly digest, upcoming bills, the Wish List and the
start-of-month baselines draw the same balance for the same day.

- Start: `as_of - WALK_LOOKBACK_DAYS` (the engine's walk horizon). Recurring
  items due since then and still unmatched count as not yet posted.
- Purpose picks `include_unbilled_card_bills`:
  - "display" (True): the Forecast tab's walk. This month's card bills not
    yet charged ride the next card payment.
  - "safety" (False): Safety Margin's walk. It leaves those bills out of the
    card payment because Safety Margin subtracts them itself.

The walk is returned from its start; a caller that only wants as_of onward
slices it. A caller that needs history before the horizon (the Forecast
tab's year views, /monthly-summary) builds its own range: build_forecast
gives every start the same balances from the horizon on
(tests/test_forecast_walk_policy.py).
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from sqlalchemy.orm import Session

from backend import models
from backend.schemas import ForecastEntry
from backend.services.card_matching import card_matches_description
from backend.services.forecast_engine import (
    WALK_LOOKBACK_DAYS, build_forecast, find_balance_risk, risk_status,
)

WalkPurpose = Literal["display", "safety"]

__all__ = [
    "WALK_LOOKBACK_DAYS", "WalkPurpose", "floor_balances", "floor_entries", "floor_mask", "locked_payoff_in_balance", "walk_risk", "standard_walk", "walk_from",
]


def standard_walk(
    db: Session, user_id: int, account_id: int, as_of: date, end: date,
    purpose: WalkPurpose = "display", **extra,
) -> list[ForecastEntry]:
    """The standard walk from `as_of - WALK_LOOKBACK_DAYS` through `end`.
    `extra` passes build_forecast keywords through (`overrides`, `proposal`)."""
    if purpose not in ("display", "safety"):
        raise ValueError(f"unknown walk purpose: {purpose!r}")
    return build_forecast(
        db, user_id, account_id, as_of - timedelta(days=WALK_LOOKBACK_DAYS), end,
        include_unbilled_card_bills=(purpose == "display"),
        **extra,
    )


def walk_from(entries: list[ForecastEntry], as_of: date) -> list[ForecastEntry]:
    """The days of a walk on or after `as_of`."""
    return [e for e in entries if e.date >= as_of]


def _payoff_outflow(day, active_cards) -> tuple[bool, Decimal]:
    """(is this a locked card-payoff day, the dollars those payoff lines take
    out). A payoff line is a projected `is_cc_locked` line, or an actual
    negative line whose name matches an active card (a real payoff, or the
    "Payment in transit: <card>" line). Only those lines' amounts count."""
    is_payoff, outflow = False, Decimal("0")
    for t in day.transactions:
        if t.is_cc_locked or (
            t.is_actual and t.amount < 0
            and any(card_matches_description(card, t.name) for card in active_cards)
        ):
            is_payoff = True
            if t.amount < 0:
                outflow += -t.amount
    return is_payoff, outflow


def _is_income_day(day) -> bool:
    return any(t.type == "income" and t.amount > 0 for t in day.transactions)


def _locked_dips(days, active_cards) -> list[tuple[bool, Decimal]]:
    """Per forecast day: (inside a locked-payoff dip, the locked payoff dollars
    that started or joined that dip so far). A dip opens on a locked-payoff day
    and runs through to the next income day, which is outside it."""
    out, in_dip, added_back = [], False, Decimal("0")
    for day in days:
        is_payoff, outflow = _payoff_outflow(day, active_cards)
        if is_payoff:
            in_dip = True
            added_back += outflow
        if _is_income_day(day):
            in_dip, added_back = False, Decimal("0")
        out.append((in_dip, added_back))
    return out


def floor_mask(days, active_cards) -> list[bool]:
    """Per forecast day: is it outside a locked card-payoff dip? False from a
    locked-payoff day through to the next income day. This no longer decides
    the Safety floor (`floor_balances` does); it names the dip for the "after
    the {card} statement payment" cause notes."""
    return [not in_dip for in_dip, _ in _locked_dips(days, active_cards)]


def floor_balances(days, active_cards) -> list[Decimal]:
    """Per forecast day: the balance that may be the reported Safety floor.

    Outside a locked-payoff dip it is the projected balance. From a locked
    payoff through to the next income day it is the projected balance plus the
    locked payoff amounts that started or joined the dip: the balance as if
    only those locked payments were not there. Everything else on those days
    still counts (another card's estimate, ordinary bills), so a locked card
    never hides a different card's payment. The lowest value is the floor's
    AMOUNT and its day the floor's date; the amount is this candidate balance,
    not the projected balance."""
    return [
        day.projected_balance + (added_back if in_dip else Decimal("0"))
        for day, (in_dip, added_back) in zip(days, _locked_dips(days, active_cards))
    ]


def locked_payoff_in_balance(days, holder_date: date, low_date: date) -> bool:
    """Is a locked payoff dated `holder_date` still taken out of the balance on
    `low_date`? Yes once an income day has come on or after the payoff and by
    `low_date` (the dip ends there, the payment is no longer added back); no on
    a day inside the dip, where `floor_balances` adds the payment back."""
    return any(holder_date <= day.date <= low_date and _is_income_day(day) for day in days)


def floor_entries(
    db: Session, user_id: int, walk: list[ForecastEntry], start: date,
) -> list[ForecastEntry]:
    """The days on or after `start`, each carrying its floor-candidate balance
    (`floor_balances`) as `projected_balance`, so the risk figures read the
    same floor as Safety Margin: the balance is computed over the FULL `walk`
    (a locked payoff before `start` still adds back through the next income
    day, as in the Dashboard's `_lookahead_window`), then cut to `start`
    onward. The risk banner and the weekly digest read this; the amount they
    report is the candidate balance, not the projected one."""
    active_cards = db.query(models.CreditCard).filter(
        models.CreditCard.user_id == user_id,
        models.CreditCard.is_active == True,
    ).all()
    balances = floor_balances(walk, active_cards)
    return [
        e.model_copy(update={"projected_balance": b})
        for e, b in zip(walk, balances) if e.date >= start
    ]


def walk_risk(
    db: Session, user_id: int, walk: list[ForecastEntry], start: date, cushion: Decimal,
) -> tuple[dict, str]:
    """The risk banner's (risk dict, status) for `walk` from `start`.

    Amber (below the cushion) reads the floor-candidate balances (`floor_entries`): a locked statement payment is added back inside its dip, other lines still count.
    An actual overdraft never does: if the floor reads below $0 the usual
    first-breach date and amount stand; if only a locked day goes below $0, the
    status is "danger" with that first negative day's date and amount."""
    floor = floor_entries(db, user_id, walk, start)
    risk, status = find_balance_risk(floor, cushion), risk_status(floor, cushion)
    if status != "danger":
        overdraft = find_balance_risk(walk_from(walk, start), Decimal("0"))
        if overdraft["at_risk"]:
            risk = {**overdraft, "threshold": cushion}
            status = "danger"
    return risk, status


def checkpoint_delta(saved: Decimal | None, forecast_close: Decimal) -> Decimal | None:
    """A saved quarter-end balance minus the forecast close; None without a
    saved balance."""
    return None if saved is None else saved - forecast_close
