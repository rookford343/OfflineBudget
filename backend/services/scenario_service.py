"""Turning a stored scenario into something the forecast can walk, and into
real rows when it is accepted.

Kept out of routers/scenarios.py because commit, uncommit and impact are
business logic with real failure modes worth testing without HTTP in the way.
"""
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import update
from sqlalchemy.orm import Session

from backend import models
from backend.services.forecast_engine import ScenarioProposal


def _transient_item(p: models.ScenarioProposedItem, user_id: int) -> models.RecurringItem:
    """A RecurringItem that is never added to the session.

    is_active and include_in_forecast are forced True: _fires_on returns False
    for an inactive item, so a proposal that stored them could silently do
    nothing. A proposal that exists is by definition meant to be forecast.
    """
    return models.RecurringItem(
        id=-p.id,
        user_id=user_id,
        name=p.name,
        amount=p.amount,
        type=p.type,
        frequency=p.frequency,
        day_of_month=p.day_of_month,
        month_of_year=p.month_of_year,
        start_date=p.start_date,
        end_date=p.end_date,
        account_id=p.account_id,
        card_id=p.card_id,
        category_id=p.category_id,
        is_active=True,
        include_in_forecast=True,
    )


def _transient_expense(p: models.ScenarioProposedExpense, user_id: int) -> models.PlannedExpense:
    return models.PlannedExpense(
        id=-p.id,
        user_id=user_id,
        name=p.name,
        amount=p.amount,
        expected_date=p.expected_date,
        direction=p.direction,
        account_id=p.account_id,
        card_id=p.card_id,
        funding_account_id=p.funding_account_id,
        category_id=p.category_id,
    )


def get_scenario(db: Session, user_id: int, scenario_id: int) -> models.ForecastScenario | None:
    return db.query(models.ForecastScenario).filter(
        models.ForecastScenario.id == scenario_id,
        models.ForecastScenario.user_id == user_id,
    ).first()


def resolve_scenario(
    db: Session, user_id: int, scenario_id: int,
) -> tuple[list[dict], ScenarioProposal] | None:
    """(overrides, proposal) for build_forecast, or None if no such scenario.

    A COMMITTED scenario resolves to nothing at all. Its proposals are already
    real rows and its amount tweaks are already applied to real items, so
    resolving them again would count the same money twice on any chart that
    draws it.
    """
    scenario = get_scenario(db, user_id, scenario_id)
    if scenario is None:
        return None
    if scenario.status == "committed":
        return [], ScenarioProposal()

    overrides = [
        {"recurring_item_id": o.recurring_item_id, "amount_delta": o.amount_delta}
        for o in scenario.overrides
    ]
    proposal = ScenarioProposal(
        items=tuple(_transient_item(p, user_id) for p in scenario.proposed_items),
        expenses=tuple(_transient_expense(p, user_id) for p in scenario.proposed_expenses),
    )
    return overrides, proposal


class ScenarioAlreadyCommitted(Exception):
    pass


class ScenarioNotCommitted(Exception):
    pass


class ScenarioUncommitBlocked(Exception):
    """A scenario's amount tweak -- this one's own, or another's -- still
    targets a row this scenario created. Deleting that row would violate the
    FK constraint on ScenarioOverride.recurring_item_id (nullable=False, no
    ondelete) and crash mid-uncommit, stranding this scenario as committed
    forever -- so it is detected and refused before the first delete
    instead."""

    def __init__(self, blocking_scenario_name: str, recurring_item_id: int, is_self: bool):
        self.blocking_scenario_name = blocking_scenario_name
        self.recurring_item_id = recurring_item_id
        self.is_self = is_self
        super().__init__(
            f"recurring item {recurring_item_id} still has a tweak from scenario "
            f"{blocking_scenario_name!r} (is_self={is_self})"
        )


class ScenarioPaymentsPosted(Exception):
    """Mirrors ScenarioUncommitBlocked's FK guard for the OTHER foreign key
    that points at a RecurringItem this scenario created:
    Transaction.recurring_item_id (nullable, no ondelete). Bank sync links a
    real posted payment to a RecurringItem this way, and deleting that item
    mid-uncommit would hit the identical FK crash ScenarioUncommitBlocked
    guards against -- so it is detected and refused before the first delete
    too, same as that case."""

    def __init__(self, recurring_item_id: int):
        self.recurring_item_id = recurring_item_id
        super().__init__(
            f"recurring item {recurring_item_id} already has posted transactions"
        )


class ScenarioCommitConflict(Exception):
    """A different, already-committed scenario already tweaked this item.
    Stacking a second tweak on top would leave only room to remember one
    committed_previous_amount, permanently losing the true original amount
    the moment both scenarios were uncommitted in sequence."""

    def __init__(self, conflicting_scenario_name: str, item_name: str, recurring_item_id: int):
        self.conflicting_scenario_name = conflicting_scenario_name
        self.item_name = item_name
        self.recurring_item_id = recurring_item_id
        super().__init__(
            f"item {item_name!r} (id {recurring_item_id}) is already tweaked by "
            f"committed scenario {conflicting_scenario_name!r}"
        )


class ScenarioDuplicateOverride(Exception):
    """Two overrides within the SAME scenario target the same recurring item.
    Committing would apply the second on top of the amount the first already
    changed, and record that already-tweaked value as committed_previous_amount
    -- permanently losing the true original the moment the scenario is
    uncommitted. This sits outside the cross-scenario conflict check by
    construction, since that one only ever compares against OTHER scenarios."""

    def __init__(self, item_name: str, recurring_item_id: int):
        self.item_name = item_name
        self.recurring_item_id = recurring_item_id
        super().__init__(
            f"more than one override in this scenario targets item {item_name!r} "
            f"(id {recurring_item_id})"
        )


class ScenarioAccountNotOwned(Exception):
    def __init__(self, account_id: int):
        self.account_id = account_id
        super().__init__(f"account {account_id} is not owned by this user")


class ScenarioBonusPlanOverride(Exception):
    """An amount tweak targets a recurring item that has a BonusPlan. The
    forecast engine ignores item.amount for a bonus item -- it derives the
    amount from the plan instead (forecast_engine.py's bonus_gross_amt) --
    and refresh_item_amounts overwrites item.amount right back to the plan's
    own figure on every save and every 20-minute scheduler sweep regardless.
    Committing a tweak here would therefore silently do nothing, so it is
    refused up front, before any row is created or mutated, same as the
    other guards in commit_scenario."""

    def __init__(self, item_name: str, recurring_item_id: int):
        self.item_name = item_name
        self.recurring_item_id = recurring_item_id
        super().__init__(
            f"item {item_name!r} (id {recurring_item_id}) has a bonus plan. "
            "Edit the bonus plan instead of a scenario tweak."
        )


def _assert_account_owned(db: Session, user_id: int, account_id: int | None) -> None:
    """Mirrors routers/recurring.py's _assert_account_owned: commit creates
    real RecurringItem/PlannedExpense rows from proposal data that was never
    itself validated against the committing user's accounts."""
    if account_id is None:
        return
    owned = db.query(models.Account).filter(
        models.Account.id == account_id,
        models.Account.user_id == user_id,
    ).first()
    if owned is None:
        raise ScenarioAccountNotOwned(account_id)


def commit_scenario(db: Session, user_id: int, scenario_id: int) -> dict:
    """Materialize a scenario into real rows, recording what it created.

    One transaction: a half-committed scenario would leave proposals whose
    committed_* links point at rows that may or may not exist, which uncommit
    cannot reason about. Every guard below is checked in full before any row
    is created or mutated, so a refusal never leaves partial work behind.
    """
    scenario = get_scenario(db, user_id, scenario_id)
    if scenario is None:
        raise LookupError("Scenario not found")

    for p in scenario.proposed_items:
        _assert_account_owned(db, user_id, p.account_id)
    for p in scenario.proposed_expenses:
        _assert_account_owned(db, user_id, p.account_id)

    seen_override_targets: set[int] = set()
    for o in scenario.overrides:
        if o.recurring_item_id in seen_override_targets:
            item = db.query(models.RecurringItem).filter(
                models.RecurringItem.id == o.recurring_item_id,
            ).first()
            raise ScenarioDuplicateOverride(
                item_name=item.name if item is not None else f"item {o.recurring_item_id}",
                recurring_item_id=o.recurring_item_id,
            )
        seen_override_targets.add(o.recurring_item_id)

    for o in scenario.overrides:
        conflict = (
            db.query(models.ScenarioOverride)
            .join(models.ScenarioOverride.scenario)
            .filter(
                models.ScenarioOverride.recurring_item_id == o.recurring_item_id,
                models.ScenarioOverride.scenario_id != scenario.id,
                models.ForecastScenario.status == "committed",
                models.ScenarioOverride.committed_previous_amount.isnot(None),
            )
            .first()
        )
        if conflict is not None:
            item = db.query(models.RecurringItem).filter(
                models.RecurringItem.id == o.recurring_item_id,
            ).first()
            raise ScenarioCommitConflict(
                conflicting_scenario_name=conflict.scenario.name,
                item_name=item.name if item is not None else f"item {o.recurring_item_id}",
                recurring_item_id=o.recurring_item_id,
            )

    # I3: an amount tweak on an item a BonusPlan has claimed would commit and
    # then silently do nothing (see ScenarioBonusPlanOverride) -- caught here,
    # before the write below, same as every other commit guard.
    for o in scenario.overrides:
        bonus_plan = db.query(models.BonusPlan).filter(
            models.BonusPlan.recurring_item_id == o.recurring_item_id,
        ).first()
        if bonus_plan is not None:
            item = db.query(models.RecurringItem).filter(
                models.RecurringItem.id == o.recurring_item_id,
            ).first()
            raise ScenarioBonusPlanOverride(
                item_name=item.name if item is not None else f"item {o.recurring_item_id}",
                recurring_item_id=o.recurring_item_id,
            )

    # The write itself is the concurrency guard, not a prior read: two
    # requests can both read status=="draft" before either writes, so the
    # authoritative check is this UPDATE's rowcount. Only one request's
    # conditional UPDATE can ever flip draft -> committed; the other affects
    # zero rows and is refused before it creates anything.
    now = datetime.utcnow()
    result = db.execute(
        update(models.ForecastScenario)
        .where(
            models.ForecastScenario.id == scenario_id,
            models.ForecastScenario.status == "draft",
        )
        .values(status="committed", committed_at=now)
    )
    if result.rowcount == 0:
        db.rollback()
        raise ScenarioAlreadyCommitted(scenario_id)
    scenario.status = "committed"
    scenario.committed_at = now

    items_created = 0
    for p in scenario.proposed_items:
        item = models.RecurringItem(
            user_id=user_id,
            name=p.name,
            amount=p.amount,
            type=p.type,
            frequency=p.frequency,
            day_of_month=p.day_of_month,
            month_of_year=p.month_of_year,
            start_date=p.start_date,
            end_date=p.end_date,
            account_id=p.account_id,
            card_id=p.card_id,
            category_id=p.category_id,
            is_active=True,
            include_in_forecast=True,
        )
        db.add(item)
        db.flush()
        p.committed_recurring_item_id = item.id
        items_created += 1

    expenses_created = 0
    for p in scenario.proposed_expenses:
        expense = models.PlannedExpense(
            user_id=user_id,
            name=p.name,
            amount=p.amount,
            expected_date=p.expected_date,
            direction=p.direction,
            account_id=p.account_id,
            card_id=p.card_id,
            funding_account_id=p.funding_account_id,
            category_id=p.category_id,
        )
        db.add(expense)
        db.flush()
        p.committed_planned_expense_id = expense.id
        expenses_created += 1

    overrides_applied = 0
    for o in scenario.overrides:
        item = db.query(models.RecurringItem).filter(
            models.RecurringItem.id == o.recurring_item_id,
            models.RecurringItem.user_id == user_id,
        ).first()
        if item is None:
            # The item the tweak referred to is gone. Nothing to apply, and
            # nothing for uncommit to restore -- skipped rather than failing
            # the whole commit over one stale reference.
            continue
        o.committed_previous_amount = item.amount
        item.amount = item.amount + o.amount_delta
        overrides_applied += 1

    db.commit()
    return {
        "items_created": items_created,
        "expenses_created": expenses_created,
        "overrides_applied": overrides_applied,
    }


def uncommit_scenario(db: Session, user_id: int, scenario_id: int) -> dict:
    """Reverse a commit: delete the rows it created, restore the amounts it
    changed, clear the links, return the scenario to draft.

    Idempotent about rows already gone -- a row deleted by hand is skipped,
    not an error. Edits made to a created row after commit are LOST: the row
    is deleted regardless. Refusing instead would mean fingerprinting every
    created row and surfacing a refusal the user cannot resolve.

    One case IS refused, up front, before any delete: if ANY scenario's
    amount tweak still points at an item this scenario created -- another
    scenario's, or this one's own (e.g. an override added through the
    overrides route after this scenario was already committed, which has no
    status guard) -- deleting that item would violate the FK constraint on
    ScenarioOverride.recurring_item_id and crash mid-uncommit, stranding this
    scenario as committed forever. That is checked in one query covering
    every row this scenario created, before the first delete, so the refusal
    is atomic and partial work is impossible.
    """
    scenario = get_scenario(db, user_id, scenario_id)
    if scenario is None:
        raise LookupError("Scenario not found")
    if scenario.status != "committed":
        raise ScenarioNotCommitted(scenario_id)

    committed_item_ids = [
        p.committed_recurring_item_id
        for p in scenario.proposed_items
        if p.committed_recurring_item_id is not None
    ]
    if committed_item_ids:
        # RULING: checked before the ScenarioOverride guard below, for the
        # same reason -- a posted Transaction blocks the delete just as hard
        # as a live ScenarioOverride does, and is reachable with no
        # cross-scenario or authz bug at all (bank sync alone links it).
        posted = (
            db.query(models.Transaction)
            .filter(
                models.Transaction.recurring_item_id.in_(committed_item_ids),
            )
            .order_by(models.Transaction.id.asc())
            .first()
        )
        if posted is not None:
            raise ScenarioPaymentsPosted(posted.recurring_item_id)

        # No scenario_id exclusion here -- a self-override (this scenario
        # tweaking an item it created) reproduces the identical FK crash, and
        # is reachable with no cross-scenario or authz bug at all.
        blocking = (
            db.query(models.ScenarioOverride)
            .filter(
                models.ScenarioOverride.recurring_item_id.in_(committed_item_ids),
            )
            .order_by(models.ScenarioOverride.id.asc())
            .first()
        )
        if blocking is not None:
            raise ScenarioUncommitBlocked(
                blocking_scenario_name=blocking.scenario.name,
                recurring_item_id=blocking.recurring_item_id,
                is_self=(blocking.scenario_id == scenario.id),
            )

    # Clear each back-link and flush it BEFORE deleting the row it points at.
    # committed_recurring_item_id/committed_planned_expense_id are plain FK
    # columns with no relationship() mapping, so the ORM's unit-of-work has no
    # dependency information telling it the UPDATE must precede the DELETE --
    # left to its own ordering, it can (and did) emit the DELETE first and hit
    # the same FK constraint C1 refuses for the ScenarioOverride case.
    items_removed = 0
    for p in scenario.proposed_items:
        if p.committed_recurring_item_id is None:
            continue
        item_id = p.committed_recurring_item_id
        p.committed_recurring_item_id = None
        db.flush()
        item = db.query(models.RecurringItem).filter(
            models.RecurringItem.id == item_id,
            models.RecurringItem.user_id == user_id,
        ).first()
        if item is not None:
            db.delete(item)
            items_removed += 1
        # else: the link (just captured, just nulled above) pointed at a row
        # that's already gone. Genuinely unreachable while foreign keys are
        # enforced -- a live link blocks that row's deletion everywhere else
        # in the app, which is what the guard above exists to guarantee -- so
        # this only defends against a restored backup or an externally /
        # manually modified database.

    expenses_removed = 0
    for p in scenario.proposed_expenses:
        if p.committed_planned_expense_id is None:
            continue
        expense_id = p.committed_planned_expense_id
        p.committed_planned_expense_id = None
        db.flush()
        expense = db.query(models.PlannedExpense).filter(
            models.PlannedExpense.id == expense_id,
            models.PlannedExpense.user_id == user_id,
        ).first()
        if expense is not None:
            db.delete(expense)
            expenses_removed += 1
        # else: same defensive case as the items loop above.

    overrides_restored = 0
    for o in scenario.overrides:
        if o.committed_previous_amount is None:
            continue
        item = db.query(models.RecurringItem).filter(
            models.RecurringItem.id == o.recurring_item_id,
            models.RecurringItem.user_id == user_id,
        ).first()
        if item is not None:
            item.amount = o.committed_previous_amount
            overrides_restored += 1
        o.committed_previous_amount = None

    scenario.status = "draft"
    scenario.committed_at = None
    db.commit()
    return {
        "items_removed": items_removed,
        "expenses_removed": expenses_removed,
        "overrides_restored": overrides_restored,
    }


from backend.services.budget_snapshot import compute_budget_snapshot
from backend.services.recurring_math import monthly_equivalent


def _total_monthly_commitments(
    db: Session, user_id: int, extra_items: list,
    overrides: list[dict] | None = None,
) -> Decimal:
    """Sum of every active expense recurring item's monthly-equivalent cost,
    proposals AND amount tweaks included -- end-dated items too, deliberately
    not filtered out.

    A tweak is an `amount_delta` on an existing item, so it is folded in by
    costing that item at its tweaked amount rather than by adding the raw
    delta: a delta on a quarterly or yearly item is not a monthly delta. The
    tweaked amount is carried on a throwaway stand-in, never written onto the
    ORM row -- assigning to `item.amount` here would be flushed to the
    database by the next query in the same session, turning a read-only
    preview into a real edit of a real bill.

    A temporary commitment (an installment plan, anything with an end_date)
    still costs money every month it's active, and seeing that cost show up
    when a scenario proposes one is the whole point of this feature -- a
    strip of $50.00/mo that quietly excluded itself because it happens to
    end someday would hide the exact thing being tested.

    This is NOT the same total as the Recurring page's Ongoing-vs-Temporary
    "ongoing" figure -- it equals that card's ongoing total PLUS its ending
    total, because both are active expenses right now. What IS shared with
    that page: recurring_math.monthly_equivalent, the same per-item
    monthly-equivalent helper /recurring/breakdown uses, so the two screens'
    rounding agrees even though the totals being compared aren't the same
    total.
    """
    delta_by_item_id = {
        o["recurring_item_id"]: Decimal(str(o["amount_delta"]))
        for o in (overrides or [])
    }
    items = db.query(models.RecurringItem).filter(
        models.RecurringItem.user_id == user_id,
        models.RecurringItem.is_active == True,
        models.RecurringItem.type == models.RecurringType.expense,
    ).all()
    total = Decimal("0")
    for item in items + [i for i in extra_items if i.type == models.RecurringType.expense]:
        delta = delta_by_item_id.get(item.id)
        if delta:
            item = SimpleNamespace(amount=item.amount + delta, frequency=item.frequency,
                                   active_months=getattr(item, "active_months", None))
        total += monthly_equivalent(item, date.today().month)
    return total


def _impact_column(db, user, account_id, proposal, overrides=None) -> dict:
    snapshot = compute_budget_snapshot(
        db, user, account_id, proposal=proposal, overrides=overrides,
    )
    extra_items = list(proposal.items) if proposal else []
    return {
        "low": snapshot.lookahead_minimum,
        "low_date": snapshot.lookahead_minimum_date,
        "safety_margin_weekly": snapshot.safety_margin_weekly,
        "total_monthly_commitments": _total_monthly_commitments(
            db, user.id, extra_items, overrides,
        ),
    }


def scenario_impact(db: Session, user: models.User, account_id: int, scenario_id: int) -> dict:
    """Baseline and scenario side by side. Raises LookupError if no scenario.

    Both halves of what `resolve_scenario` returns are threaded through, not
    just the proposals: a scenario is allowed to hold nothing but amount
    tweaks, and for that shape the strip used to report the scenario column as
    identical to the baseline in every figure while the comparison chart on
    the same page drew the two lines diverging. The strip is the panel read
    just before Commit, so agreeing with the chart is the whole job.
    """
    resolved = resolve_scenario(db, user.id, scenario_id)
    if resolved is None:
        raise LookupError("Scenario not found")
    overrides, proposal = resolved
    return {
        "baseline": _impact_column(db, user, account_id, None),
        "scenario": _impact_column(db, user, account_id, proposal, overrides),
    }
