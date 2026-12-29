"""Bonus allocation: when an annual bonus lands, move part of it straight to
savings accounts the user chose, on the same day (see models.BonusAllocationStep
and models.User.bonus_shortfall_account_id / bonus_shortfall_round_to).

split_bonus() is the pure waterfall math; allocation_transfers() walks every
BonusPlan to find payouts in a window and groups+splits them per source
account/date. forecast_engine.py injects the result into the day walk the
same way it injects PlannedTransfer rows.

A "keep" step reserves part of the bonus in the source account: enough to
cover that account's forecast low from the payout until the next bonus into
it. The reserve is sized by a dry-run forecast (_keep_sizing) and handed to
split_bonus as a plain mapping, so split_bonus stays pure. The keep step also
guarantees the result: the money that stays in checking rises by at least the
sized need versus the split without a keep step, so later steps that do not
shrink one-for-one (percent legs, coarser rounding) are cut to make up the rest.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from sqlalchemy import event
from sqlalchemy.orm import Session

from backend import models

CENT = Decimal("0.01")
KEEP_DEFAULT_ROUND_TO = Decimal("1000")
# How far past a payout to scan for "the next bonus into this account", and
# the look-ahead used when there is none.
_NEXT_PAYOUT_SCAN_DAYS = 400
_NO_NEXT_PAYOUT_DAYS = 365


def round_down(amount: Decimal, to: Decimal | None) -> Decimal:
    """Floor `amount` to a multiple of `to` when `to` is set and > 0,
    otherwise just floor to cents (not the default ROUND_HALF_EVEN quantize
    -- this is a floor in both cases, never rounds up)."""
    if to is not None and to > 0:
        steps = (amount / to).to_integral_value(rounding=ROUND_FLOOR)
        return (steps * to).quantize(CENT)
    return amount.quantize(CENT, rounding=ROUND_FLOOR)


def round_up(amount: Decimal, to: Decimal | None) -> Decimal:
    """Ceil `amount` to a multiple of `to` (KEEP_DEFAULT_ROUND_TO when `to`
    is unset or not positive)."""
    step = to if to is not None and to > 0 else KEEP_DEFAULT_ROUND_TO
    return ((amount / step).to_integral_value(rounding=ROUND_CEILING) * step).quantize(CENT)


def _ceil_to(amount: Decimal, to: Decimal | None) -> Decimal:
    """Ceil `amount` to a multiple of `to`, or to cents when `to` is unset."""
    step = to if to is not None and to > 0 else CENT
    return ((amount / step).to_integral_value(rounding=ROUND_CEILING) * step).quantize(CENT)


def moved_out(legs: list[tuple[int, Decimal]], source_id: int) -> Decimal:
    """What a split takes out of the source account (a leg to the source
    itself is not a transfer)."""
    return sum((a for acct, a in legs if acct != source_id), Decimal("0"))


def shortfall_applies(total: Decimal, steps: list, shortfall_account_id: int | None) -> bool:
    """The bonus cannot cover the fixed steps and a shortfall account is set."""
    fixed_needed = sum((s.value for s in steps if s.kind == "fixed"), Decimal("0"))
    return total < fixed_needed and shortfall_account_id is not None


def waterfall(
    total: Decimal,
    steps: list,
    shortfall_account_id: int | None,
    shortfall_round_to: Decimal | None,
    keep_reserves: dict[int, Decimal] | None = None,
    keep_needs: dict[int, Decimal] | None = None,
) -> tuple[list[tuple[int, Decimal]], dict[int, Decimal]]:
    """The waterfall behind split_bonus: (account_id, amount) legs plus how
    much each keep step actually held back (step id -> amount).

    `keep_needs` (keep step id -> the uncapped need the reserve was sized
    from) makes the keep step a guarantee: the money staying in the source
    account must exceed what the same split without a keep step leaves by at
    least the need. Holding back the reserve only does that when the later
    steps shrink one-for-one, which a percent leg (a share of the total) or a
    coarser rounding does not; so any shortfall is taken out of the later
    legs, last step first, each cut rounded UP to that leg's own rounding so
    the leg stays a multiple of it. Earlier steps are never cut, and when the
    bonus cannot cover the need the later legs go to zero and no further."""
    keep_reserves = keep_reserves or {}
    keep_needs = keep_needs or {}
    # The shortfall rule is about the fixed amounts only: a keep step never
    # makes a bonus "short".
    if shortfall_applies(total, steps, shortfall_account_id):
        amt = round_down(total, shortfall_round_to)
        return ([(shortfall_account_id, amt)] if amt > 0 else []), {}

    results: list[tuple[int, Decimal]] = []
    after_keep: list[tuple[int, Decimal | None]] = []  # (index into results, round_to) of legs after the keep step
    kept: dict[int, Decimal] = {}
    keep_step = None
    remaining = total
    for s in steps:
        if s.kind == "keep":
            keep_step = s
            # Stays in the source account: capped at what is left at this
            # position, never a transfer.
            held = min(keep_reserves.get(getattr(s, "id", None), Decimal("0")), remaining)
            remaining -= held
            kept[getattr(s, "id", None)] = held
            continue
        if s.kind == "fixed":
            amt = round_down(min(s.value, remaining), s.round_to)
        elif s.kind == "percent":
            amt = round_down(total * s.value / 100, s.round_to)
            amt = min(amt, remaining)
        else:  # rest
            amt = round_down(remaining, s.round_to)
        remaining -= amt
        if amt == 0:
            continue
        if keep_step is not None:
            after_keep.append((len(results), s.round_to))
        results.append((s.account_id, amt))

    need = keep_needs.get(getattr(keep_step, "id", None), Decimal("0")) if keep_step is not None else Decimal("0")
    if need > 0 and after_keep:
        without, _ = waterfall(total, steps, shortfall_account_id, shortfall_round_to)
        source = keep_step.account_id
        deficit = need - (moved_out(without, source) - moved_out(results, source))
        for i, step_round in reversed(after_keep):
            if deficit <= 0:
                break
            acct, amt = results[i]
            if acct == source:
                continue  # cutting it would not put anything more in the source
            cut = min(amt, _ceil_to(deficit, step_round))
            results[i] = (acct, amt - cut)
            deficit -= cut
        results = [(a, m) for a, m in results if m > 0]
    return results, kept


def split_bonus(
    total: Decimal,
    steps: list,
    shortfall_account_id: int | None,
    shortfall_round_to: Decimal | None,
    keep_reserves: dict[int, Decimal] | None = None,
    keep_needs: dict[int, Decimal] | None = None,
) -> list[tuple[int, Decimal]]:
    """Waterfall `total` across `steps` (in position order), returning
    (account_id, amount) pairs. Whatever isn't moved stays in checking.
    `keep_reserves` maps a keep step's id to the amount it holds back and
    `keep_needs` to the need it was sized from (both sized by
    allocation_transfers; this function stays pure)."""
    return waterfall(total, steps, shortfall_account_id, shortfall_round_to, keep_reserves, keep_needs)[0]


@dataclass(frozen=True)
class AllocationTransfer:
    from_account_id: int
    to_account_id: int
    amount: Decimal
    to_name: str
    from_name: str


@dataclass(frozen=True)
class KeepSizing:
    reserve: Decimal  # uncapped; the waterfall caps it at what remains
    need: Decimal  # cushion + floor - low, before rounding up; 0 when the low stays above it
    low_amount: Decimal | None
    low_date: date | None


@dataclass(frozen=True)
class KeepInfo:
    account_id: int
    amount: Decimal  # what the keep step really adds to checking: stays with it minus stays without it
    need: Decimal  # uncapped: what the low asked for before the bonus capped it
    reason: str  # "not_needed" | "covered" | "partial" | "shortfall_rule"
    leftover: Decimal  # what stays in checking anyway (stays minus amount)
    low_amount: Decimal | None
    low_date: date | None

    @property
    def still_needed(self) -> Decimal:
        """What the low still lacks after the kept amount (never below zero)."""
        return max(self.need - self.amount, Decimal("0"))


@dataclass(frozen=True)
class PayoutPreview:
    date: date
    total: Decimal
    legs: list[tuple[int, Decimal]]
    keep: KeepInfo | None
    stays: Decimal  # everything left in the source account, keep included (legs to the source itself do not move)
    source_account_id: int


@dataclass(frozen=True)
class _Config:
    steps: list
    shortfall_account_id: int | None
    shortfall_round_to: Decimal | None
    accounts: dict[int, models.Account]

    @property
    def signature(self) -> tuple:
        return (
            tuple((s.kind, s.account_id, s.value, s.round_to) for s in self.steps),
            self.shortfall_account_id, self.shortfall_round_to,
        )


# ── Memo for keep sizing ──────────────────────────────────────────────────
# build_forecast calls allocation_transfers on every walk (bridges and every
# account's year views included) and each keep sizing is itself a full
# forecast walk. The reserve is memoized per (user, payout date, source
# account, config, overrides, scenario proposal) on the Session, and dropped
# on any write through it. A proposal is keyed by identity for the life of one
# request (the entry keeps the proposal alive, so its id cannot be reused).

_CACHE_KEY = "bonus_keep_sizing"
_DRAFT_KEY = "bonus_allocation_draft"


def _drop_cache(session, *_args, **_kwargs) -> None:
    session.info.pop(_CACHE_KEY, None)


event.listen(Session, "after_flush", _drop_cache)
event.listen(Session, "after_commit", _drop_cache)
event.listen(Session, "after_rollback", _drop_cache)
event.listen(Session, "after_bulk_update", lambda ctx: _drop_cache(ctx.session))
event.listen(Session, "after_bulk_delete", lambda ctx: _drop_cache(ctx.session))


class draft_allocation:
    """Context manager: allocate with an unsaved draft (a schemas.BonusAllocationIn)
    instead of the stored steps, for the settings preview. Writes nothing."""

    def __init__(self, db: Session, draft) -> None:
        self.db, self.draft = db, draft

    def __enter__(self):
        self.db.info[_DRAFT_KEY] = self.draft
        return self

    def __exit__(self, *exc) -> None:
        self.db.info.pop(_DRAFT_KEY, None)


def _load_config(db: Session, user: models.User) -> _Config | None:
    draft = db.info.get(_DRAFT_KEY)
    if draft is not None:
        steps = [
            models.BonusAllocationStep(
                id=i + 1, user_id=user.id, position=i, account_id=s.account_id,
                kind=s.kind, value=s.value, round_to=s.round_to,
            )
            for i, s in enumerate(draft.steps)
        ]
        shortfall_account_id = draft.shortfall_account_id
        shortfall_round_to = draft.shortfall_round_to
    else:
        steps = (
            db.query(models.BonusAllocationStep)
            .filter(models.BonusAllocationStep.user_id == user.id)
            .order_by(models.BonusAllocationStep.position)
            .all()
        )
        shortfall_account_id = user.bonus_shortfall_account_id
        shortfall_round_to = user.bonus_shortfall_round_to
    if not steps and shortfall_account_id is None:
        return None

    # Active accounts only -- a step, the shortfall account, or a bonus
    # item's own account that's been deactivated since is skipped below
    # rather than moving money to/from a closed account.
    accounts = {
        a.id: a for a in db.query(models.Account).filter(
            models.Account.user_id == user.id, models.Account.is_active == True,
        ).all()
    }
    steps = [s for s in steps if s.account_id in accounts]
    if shortfall_account_id is not None and shortfall_account_id not in accounts:
        shortfall_account_id = None
        shortfall_round_to = None
    if not steps and shortfall_account_id is None:
        return None
    return _Config(steps, shortfall_account_id, shortfall_round_to, accounts)


def _collect_groups(
    db: Session, user: models.User, accounts: dict[int, models.Account],
    start: date, end: date, override_map: dict[int, Decimal],
) -> dict[tuple[date, int], Decimal]:
    """Every bonus payout in [start, end] summed per (shifted payout date,
    source account)."""
    # Deferred imports -- forecast_engine.py imports this module at call time
    # (to splice the result into its day walk), so importing it back at
    # module scope here would be a circular import.
    from backend.services.bonus_plans import bonus_gross, bonus_net, is_bonus_shaped, payout_date, plans_by_item
    from backend.services.forecast_engine import _adjust_for_weekend

    groups: dict[tuple[date, int], Decimal] = {}
    for item_id, plan in plans_by_item(db, user.id).items():
        item = plan.recurring_item
        # Mirrors build_forecast's own filters exactly: is_bonus_shaped +
        # is_active (the plan/forecast guard), include_in_forecast (the
        # engine drops these from the day walk entirely -- see
        # build_forecast's recurring_items comprehension), and now the
        # item's own account must still be active too.
        if not is_bonus_shaped(item) or not item.is_active or not item.include_in_forecast:
            continue
        if item.account_id not in accounts:
            continue

        actual_dates = [
            t.date for t in db.query(models.Transaction).filter(
                models.Transaction.user_id == user.id,
                models.Transaction.recurring_item_id == item.id,
                models.Transaction.is_actual == True,
            ).all()
        ]

        # end.year + 1 covers a Jan 1/2/3 payout that shifts back onto Dec
        # 29-31 of end.year -- the shift only ever moves a date EARLIER, so
        # start.year - 1 could never shift forward into the window.
        for year in range(start.year, end.year + 2):
            natural_date = payout_date(item, year)
            if item.start_date > natural_date:
                continue
            if item.end_date and item.end_date < natural_date:
                continue
            shifted_date = _adjust_for_weekend(natural_date)
            if shifted_date < start or shifted_date > end:
                continue
            # Mirrors build_forecast's two actual-suppression checks: the
            # shifted (Friday) date's month in general, AND the natural
            # Sat/Sun date's own month specifically -- a shift that crosses
            # a month boundary (e.g. a May 1 Saturday payout pulled back to
            # Apr 30) would otherwise miss an actual dated on the real May 1.
            if any(
                (d.year == shifted_date.year and d.month == shifted_date.month)
                or (d.year == natural_date.year and d.month == natural_date.month)
                for d in actual_dates
            ):
                continue

            gross = bonus_gross(plan, user, year)
            if gross is None:
                continue
            net = bonus_net(plan, gross) + override_map.get(item.id, Decimal("0"))
            if net <= 0:
                continue

            key = (shifted_date, item.account_id)
            groups[key] = groups.get(key, Decimal("0")) + net
    return groups


def _keep_sizing(
    db: Session, user: models.User, cfg: _Config, step, d: date, source_id: int,
    later_payouts: list[date], overrides: list[dict] | None, proposal,
) -> KeepSizing:
    """How much of the payout on `d` must stay in `source_id` so its forecast
    never falls below the user's cushion (plus the step's extra floor) before
    the next bonus into the same account. Sized on a dry-run forecast that is
    passed size_keep_steps=False and keep_sizes_upto=d, as is every walk
    inside it (its bridge included). Payouts dated before `d` keep their own
    (memoized) reserve in that walk, so the dry run starts from the balance the
    real walk has; payout `d` and later ones reserve 0, so sizing never sizes
    the payout it is sizing or a later one. Each payout is sized once per memo
    lifetime: one dry run per payout, not a tree of them."""
    cache: dict = db.info.setdefault(_CACHE_KEY, {})
    overrides_key = tuple(sorted((o["recurring_item_id"], str(o["amount_delta"])) for o in overrides or []))
    key = (user.id, d, source_id, cfg.signature, overrides_key, id(proposal), date.today())
    hit = cache.get(key)
    if hit is not None and hit[1] is proposal:
        return hit[0]

    from backend.services import forecast_engine
    from backend.services.cushion import cushion_for

    next_payout = min((x for x in later_payouts if x > d), default=None)
    span_end = next_payout - timedelta(days=1) if next_payout else d + timedelta(days=_NO_NEXT_PAYOUT_DAYS)
    entries = forecast_engine.build_forecast(
        db, user.id, source_id, d, span_end,
        overrides=overrides, proposal=proposal, size_keep_steps=False,
        keep_sizes_upto=d,
    )
    if not entries:
        sizing = KeepSizing(Decimal("0"), Decimal("0"), None, None)
    else:
        low = min(entries, key=lambda e: e.projected_balance)
        floor = cushion_for(user) + (step.value or Decimal("0"))
        need = max(floor - Decimal(low.projected_balance), Decimal("0"))
        reserve = round_up(need, step.round_to) if need > 0 else Decimal("0")
        sizing = KeepSizing(reserve, need, Decimal(low.projected_balance), low.date)
    cache[key] = (sizing, proposal)
    return sizing


def _split_group(
    db: Session, user: models.User, cfg: _Config, d: date, source_id: int, total: Decimal,
    later_payouts: list[date], overrides, proposal, size_keep_steps: bool,
) -> tuple[list[tuple[int, Decimal]], KeepInfo | None]:
    reserves: dict[int, Decimal] = {}
    needs: dict[int, Decimal] = {}
    sizing: KeepSizing | None = None
    keep_step = None
    shortfall = False
    if size_keep_steps:
        # Only the first keep step on the source account is honored (the API
        # allows one); a keep step on another account is not this payout's.
        keep_step = next((s for s in cfg.steps if s.kind == "keep" and s.account_id == source_id), None)
        shortfall = keep_step is not None and shortfall_applies(total, cfg.steps, cfg.shortfall_account_id)
        if keep_step is not None and not shortfall:
            sizing = _keep_sizing(db, user, cfg, keep_step, d, source_id, later_payouts, overrides, proposal)
            reserves[keep_step.id] = sizing.reserve
            needs[keep_step.id] = sizing.need
    steps = [s for s in cfg.steps if s.kind != "keep" or s is keep_step]
    legs, _ = waterfall(total, steps, cfg.shortfall_account_id, cfg.shortfall_round_to, reserves, needs)
    if keep_step is None:
        return legs, None
    if shortfall:
        return legs, KeepInfo(source_id, Decimal("0"), Decimal("0"), "shortfall_rule",
                              total - moved_out(legs, source_id), None, None)
    # What the keep step really adds to checking is measured against the same
    # split with no keep step, not taken from the reserve it asked for.
    base, _ = waterfall(total, steps, cfg.shortfall_account_id, cfg.shortfall_round_to)
    gain = moved_out(base, source_id) - moved_out(legs, source_id)
    if sizing.need <= 0:
        reason = "not_needed"
    elif gain >= sizing.need:
        reason = "covered"
    else:
        reason = "partial"
    leftover = total - moved_out(legs, source_id) - gain
    info = KeepInfo(source_id, gain, sizing.need, reason, leftover, sizing.low_amount, sizing.low_date)
    return legs, info


def _later_payouts_by_source(groups: dict[tuple[date, int], Decimal]) -> dict[int, list[date]]:
    out: dict[int, list[date]] = {}
    for (d, src) in groups:
        out.setdefault(src, []).append(d)
    return out


def allocation_transfers(
    db: Session, user: models.User, start: date, end: date,
    override_map: dict[int, Decimal] | None = None,
    *, overrides: list[dict] | None = None, proposal=None, size_keep_steps: bool = True,
    keep_sizes_upto: date | None = None,
) -> dict[date, list[AllocationTransfer]]:
    """Every bonus payout in [start, end], grouped by (shifted payout date,
    source account) and split per the user's steps/shortfall settings.

    `override_map` is forecast_engine.build_forecast's own recurring_item_id
    -> amount_delta map (scenario overrides) -- passed through so a scenario
    that changes a bonus's amount changes what gets split too, instead of
    this always splitting the real, unmodified net. `overrides`/`proposal`
    are the same scenario inputs, handed on to keep sizing's dry-run forecast.

    `size_keep_steps=False` makes keep steps reserve 0 -- the dry run that
    sizes a keep step uses it (and passes it on to every walk inside the dry
    run) so sizing never sizes another payout. `keep_sizes_upto=d` exempts
    payouts dated before `d`: they are sized as usual (a memo hit when sized
    in date order), so a later payout's dry run starts from the balance the
    real walk has. Payout `d` itself and later ones still reserve 0."""
    override_map = override_map or {}
    cfg = _load_config(db, user)
    if cfg is None:
        return {}

    sizing_keep = (size_keep_steps or keep_sizes_upto is not None) and any(s.kind == "keep" for s in cfg.steps)
    # Keep sizing needs the NEXT payout into each account, which may fall
    # after the window.
    scan_end = end + timedelta(days=_NEXT_PAYOUT_SCAN_DAYS + 1) if sizing_keep else end
    all_groups = _collect_groups(db, user, cfg.accounts, start, scan_end, override_map)
    later = _later_payouts_by_source(all_groups)

    result: dict[date, list[AllocationTransfer]] = {}
    # Date order: each payout's dry run then finds the earlier ones memoized.
    for (d, source_account_id), total in sorted(all_groups.items(), key=lambda kv: kv[0]):
        if d > end:
            continue
        sizes_this = size_keep_steps or (keep_sizes_upto is not None and d < keep_sizes_upto)
        legs, _ = _split_group(
            db, user, cfg, d, source_account_id, total, later.get(source_account_id, []),
            overrides, proposal, sizes_this,
        )
        for dest_account_id, amount in legs:
            if dest_account_id == source_account_id:
                continue
            from_acct = cfg.accounts.get(source_account_id)
            to_acct = cfg.accounts.get(dest_account_id)
            result.setdefault(d, []).append(AllocationTransfer(
                from_account_id=source_account_id,
                to_account_id=dest_account_id,
                amount=amount,
                to_name=to_acct.name if to_acct else "",
                from_name=from_acct.name if from_acct else "",
            ))
    return result


def next_payout_preview(db: Session, user: models.User, today: date | None = None) -> PayoutPreview | None:
    """The next bonus payout split the way the forecast will split it, keep
    reserve and the low it covers included. None when no payout is ahead or
    nothing is configured. Honors draft_allocation()."""
    today = today or date.today()
    cfg = _load_config(db, user)
    if cfg is None:
        return None
    groups = _collect_groups(db, user, cfg.accounts, today, today + timedelta(days=_NEXT_PAYOUT_SCAN_DAYS * 2), {})
    if not groups:
        return None
    d, source_id = min(groups)
    later = _later_payouts_by_source(groups)
    total = groups[(d, source_id)]
    legs, keep = _split_group(db, user, cfg, d, source_id, total, later.get(source_id, []), None, None, True)
    return PayoutPreview(
        date=d, total=total, legs=legs, keep=keep,
        stays=total - moved_out(legs, source_id), source_account_id=source_id,
    )
