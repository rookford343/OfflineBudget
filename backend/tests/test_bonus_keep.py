"""Bonus allocation "keep" step: money that stays in checking to cover the
forecast's low until the next bonus. All figures made up."""
from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import models
from backend.dependencies import get_current_user
from backend.routers import bonus_plans as bonus_router
from backend.services.bonus_allocation import allocation_transfers, next_payout_preview, round_up, split_bonus
from backend.services.forecast_engine import build_forecast
from backend.tests.test_bonus_allocation import (
    _add_steps, _seed_plan, _seed_user_and_accounts, _step,
)

MM, SAV, KEEP_ID = 1, 2, 10


def _keep(account_id, value=None, round_to=None, id_=KEEP_ID):
    s = _step(account_id, "keep", value, round_to)
    s.id = id_
    return s


# ── round_up / split_bonus (pure) ─────────────────────────────────────────

def test_round_up_rounds_to_the_next_multiple():
    assert round_up(Decimal("3600"), Decimal("1000")) == Decimal("4000.00")
    assert round_up(Decimal("4000"), Decimal("1000")) == Decimal("4000.00")
    assert round_up(Decimal("0.01"), Decimal("1000")) == Decimal("1000.00")


def test_split_bonus_keep_reserve_sits_between_fixed_and_rest():
    steps = [_step(MM, "fixed", Decimal("5000")), _keep(0), _step(SAV, "rest", round_to=Decimal("1000"))]
    result = split_bonus(Decimal("14000.00"), steps, None, None, {KEEP_ID: Decimal("4000")})
    assert result == [(MM, Decimal("5000.00")), (SAV, Decimal("5000.00"))], "keep itself produces no transfer"


def test_split_bonus_keep_without_a_reserve_is_zero():
    steps = [_step(MM, "fixed", Decimal("5000")), _keep(0), _step(SAV, "rest", round_to=Decimal("1000"))]
    assert split_bonus(Decimal("14000.00"), steps, None, None) == [
        (MM, Decimal("5000.00")), (SAV, Decimal("9000.00"))]


def test_split_bonus_keep_is_capped_at_what_remains():
    steps = [_step(MM, "fixed", Decimal("5000")), _keep(0), _step(SAV, "rest", round_to=Decimal("1000"))]
    result = split_bonus(Decimal("14000.00"), steps, None, None, {KEEP_ID: Decimal("99000")})
    assert result == [(MM, Decimal("5000.00"))], "nothing left for the rest step"


def test_the_shortfall_rule_ignores_keep_steps():
    steps = [_step(MM, "fixed", Decimal("25000")), _keep(0)]
    # 19,500 < 25,000 fixed: all of it goes to the shortfall account, keep or not.
    assert split_bonus(Decimal("19500.00"), steps, SAV, Decimal("1000"), {KEEP_ID: Decimal("4000")}) == [
        (SAV, Decimal("19000.00"))]


# ── sizing ────────────────────────────────────────────────────────────────

BONUS_DAY = date(2027, 4, 15)       # Thursday
NEXT_BONUS_DAY = date(2028, 4, 14)  # 2028-04-15 is a Saturday, shifts to Friday


def _scenario(db, name, *, bill="300", steps_keep_value=None, keep_round=Decimal("1000")):
    user, checking, mm, savings = _seed_user_and_accounts(db, name)
    checking.current_balance = Decimal("1000")
    _seed_plan(db, user, checking, month=4, day=15, fixed_gross="20000", year=2027)  # net 14,000
    item2 = db.query(models.RecurringItem).filter_by(user_id=user.id).one()
    db.add(models.BonusPlanYear(plan_id=db.query(models.BonusPlan).filter_by(user_id=user.id).one().id,
                                year=2028, gross_amount=Decimal("20000")))
    if Decimal(bill) > 0:
        db.add(models.RecurringItem(
            user_id=user.id, account_id=checking.id, name="Rent", amount=Decimal(bill),
            type=models.RecurringType.expense, frequency=models.RecurringFrequency.monthly,
            day_of_month=1, start_date=date(2027, 5, 1)))
    db.commit()
    _add_steps(db, user, [
        _step(mm.id, "fixed", Decimal("5000")),
        _step(checking.id, "keep", steps_keep_value, keep_round),
        _step(savings.id, "rest", round_to=Decimal("1000")),
    ])
    return user, checking, mm, savings, item2


def _to(result, day, account_id):
    return sum((t.amount for t in result.get(day, []) if t.to_account_id == account_id), Decimal("0"))


def test_reserve_covers_the_low_until_the_next_bonus_rounded_up(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "k1")
    result = allocation_transfers(db_session, user, date(2027, 1, 1), date(2027, 12, 31))
    # Rent 300 x 12 (May 2027..Apr 2028 on the 1st) from 1,000 with the rest
    # step sweeping everything else out -> low = 1,000 - 3,600 = -2,600.
    # need = 1,000 cushion + 2,600 = 3,600 -> rounds UP to 4,000.
    assert _to(result, BONUS_DAY, mm.id) == Decimal("5000.00")
    assert _to(result, BONUS_DAY, savings.id) == Decimal("5000.00"), "rest shrinks by the 4,000 kept"


def test_reserve_leaves_checking_at_or_above_the_cushion(db_session):
    user, checking, *_ = _scenario(db_session, "k2")
    entries = build_forecast(db_session, user.id, checking.id, BONUS_DAY, NEXT_BONUS_DAY - date.resolution)
    assert min(e.projected_balance for e in entries) >= Decimal("1000")


def test_no_dip_below_the_cushion_reserves_nothing(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "k3", bill="0")
    result = allocation_transfers(db_session, user, date(2027, 1, 1), date(2027, 12, 31))
    assert _to(result, BONUS_DAY, savings.id) == Decimal("9000.00")


def test_a_dip_after_the_next_bonus_does_not_count(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "k4")
    # A second bonus into the same account on Oct 15 2027 is the April
    # payout's boundary; the big bill after it (Nov 1) must not be covered by
    # April's reserve.
    _seed_plan(db_session, user, checking, month=10, day=15, fixed_gross="20000", year=2027)
    db_session.add(models.RecurringItem(
        user_id=user.id, account_id=checking.id, name="Big roof", amount=Decimal("9000"),
        type=models.RecurringType.expense, frequency=models.RecurringFrequency.yearly,
        month_of_year=11, day_of_month=1, start_date=date(2027, 11, 1)))
    db_session.commit()
    result = allocation_transfers(db_session, user, date(2027, 1, 1), date(2027, 12, 31))
    # May..Oct rents (6 x 300) from 1,000 -> low -800 -> need 1,800 -> keep 2,000.
    assert _to(result, BONUS_DAY, savings.id) == Decimal("7000.00")


def test_the_extra_dollar_floor_adds_to_the_cushion(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "k5", steps_keep_value=Decimal("500"))
    result = allocation_transfers(db_session, user, date(2027, 1, 1), date(2027, 12, 31))
    # need = 1,000 + 500 + 2,600 = 4,100 -> 5,000
    assert _to(result, BONUS_DAY, savings.id) == Decimal("4000.00")


def test_no_next_bonus_looks_a_year_ahead(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "k6")
    plan = db_session.query(models.BonusPlan).filter_by(user_id=user.id).one()
    db_session.query(models.BonusPlanYear).filter_by(plan_id=plan.id, year=2028).delete()
    db_session.commit()
    # No 2028 gross -> no next payout; the window is payout + 365 days
    # (Apr 15 2027 .. Apr 14 2028), which still sees the same 12 rents.
    result = allocation_transfers(db_session, user, date(2027, 1, 1), date(2027, 12, 31))
    assert _to(result, BONUS_DAY, savings.id) == Decimal("5000.00")


def test_keep_on_another_account_does_not_apply_to_this_payout(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "k7")
    step = db_session.query(models.BonusAllocationStep).filter_by(user_id=user.id, kind="keep").one()
    step.account_id = savings.id
    db_session.commit()
    result = allocation_transfers(db_session, user, date(2027, 1, 1), date(2027, 12, 31))
    assert _to(result, BONUS_DAY, savings.id) == Decimal("9000.00")


def test_the_dry_run_does_not_size_keep_steps_and_is_memoized(db_session, monkeypatch):
    user, checking, mm, savings, _ = _scenario(db_session, "k8")
    import backend.services.forecast_engine as fe
    real = fe.build_forecast
    calls = []

    def spy(*a, **kw):
        calls.append(kw.get("size_keep_steps", True))
        return real(*a, **kw)

    monkeypatch.setattr(fe, "build_forecast", spy)
    window = (date(2027, 1, 1), date(2027, 12, 31))
    allocation_transfers(db_session, user, *window)
    first = calls.count(False)
    assert first == 2, "one dry run for the one payout in the window, plus its bridge walk"
    allocation_transfers(db_session, user, *window)
    assert calls.count(False) == first, "second call reuses the memoized reserve"

    # size_keep_steps=False treats keep as 0 -- no recursion into a dry run.
    calls.clear()
    out = allocation_transfers(db_session, user, *window, size_keep_steps=False)
    assert calls == []
    assert _to(out, BONUS_DAY, savings.id) == Decimal("9000.00")


def test_the_memo_is_dropped_when_data_changes(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "k9")
    window = (date(2027, 1, 1), date(2027, 12, 31))
    assert _to(allocation_transfers(db_session, user, *window), BONUS_DAY, savings.id) == Decimal("5000.00")
    rent = db_session.query(models.RecurringItem).filter_by(user_id=user.id, name="Rent").one()
    rent.amount = Decimal("100")
    db_session.commit()
    # low = 1,000 - 1,200 = -200 -> need 1,200 -> 2,000 kept -> rest 7,000
    assert _to(allocation_transfers(db_session, user, *window), BONUS_DAY, savings.id) == Decimal("7000.00")


# ── preview ───────────────────────────────────────────────────────────────

def test_next_payout_preview_reports_the_reserve_and_the_low_it_covers(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "p1")
    p = next_payout_preview(db_session, user, today=date(2027, 1, 10))
    assert p.date == BONUS_DAY
    assert p.total == Decimal("14000.00")
    assert p.keep.account_id == checking.id
    assert p.keep.amount == Decimal("4000.00")
    assert p.keep.low_amount == Decimal("-2600.00")
    assert p.keep.low_date == date(2028, 3, 31)  # Apr 1 2028 is a Saturday: the rent posts the Friday before
    assert p.legs == [(mm.id, Decimal("5000.00")), (savings.id, Decimal("5000.00"))]


def _client(db, user):
    app = FastAPI()
    app.include_router(bonus_router.router)
    app.dependency_overrides[bonus_router.get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def test_preview_endpoint_sizes_an_unsaved_draft_and_writes_nothing(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "p2")
    db_session.query(models.BonusAllocationStep).filter_by(user_id=user.id).delete()
    db_session.commit()
    body = {"steps": [
        {"account_id": mm.id, "kind": "fixed", "value": "5000"},
        {"account_id": checking.id, "kind": "keep", "round_to": "1000"},
        {"account_id": savings.id, "kind": "rest", "round_to": "1000"},
    ]}
    r = _client(db_session, user).post("/bonus-plans/allocation/preview", json=body)
    assert r.status_code == 200, r.text
    data = r.json()
    assert Decimal(data["keep"]["amount"]) == Decimal("4000.00")
    assert Decimal(data["keep"]["low_amount"]) == Decimal("-2600.00")
    assert db_session.query(models.BonusAllocationStep).filter_by(user_id=user.id).count() == 0


# ── API validation ────────────────────────────────────────────────────────

def test_allocation_accepts_a_keep_step_on_checking_and_round_trips(db_session):
    user, checking, mm, savings = _seed_user_and_accounts(db_session, "a1")
    db_session.commit()
    body = {"steps": [{"account_id": checking.id, "kind": "keep", "value": "250", "round_to": "1000"}]}
    c = _client(db_session, user)
    assert c.put("/bonus-plans/allocation", json=body).status_code == 200
    [step] = c.get("/bonus-plans/allocation").json()["steps"]
    assert step["kind"] == "keep" and Decimal(step["value"]) == Decimal("250")


@pytest.mark.parametrize("step", [
    {"kind": "keep", "value": "-1"},
    {"kind": "keep", "round_to": "0"},
])
def test_allocation_rejects_a_bad_keep_step(db_session, step):
    user, checking, mm, savings = _seed_user_and_accounts(db_session, "a2")
    db_session.commit()
    body = {"steps": [{"account_id": checking.id, **step}]}
    assert _client(db_session, user).put("/bonus-plans/allocation", json=body).status_code == 422


def test_allocation_allows_only_one_keep_step(db_session):
    user, checking, mm, savings = _seed_user_and_accounts(db_session, "a3")
    db_session.commit()
    body = {"steps": [{"account_id": checking.id, "kind": "keep"}, {"account_id": checking.id, "kind": "keep"}]}
    assert _client(db_session, user).put("/bonus-plans/allocation", json=body).status_code == 422


def test_allocation_rejects_a_keep_step_on_a_non_checking_account(db_session):
    user, checking, mm, savings = _seed_user_and_accounts(db_session, "a4")
    db_session.commit()
    body = {"steps": [{"account_id": savings.id, "kind": "keep"}]}
    assert _client(db_session, user).put("/bonus-plans/allocation", json=body).status_code == 422
    assert _client(db_session, user).post("/bonus-plans/allocation/preview", json=body).status_code == 422



# ── fix wave: sizing cost, the stays-in-checking guarantee, honest preview ──

import backend.services.forecast_engine as fe  # noqa: E402
from backend.services.cushion import cushion_for  # noqa: E402
from backend.services.forecast_engine import ScenarioProposal, build_quarters  # noqa: E402


def _custom(db, name, *, rent, steps_fn, rent_start=date(2027, 5, 1)):
    """One April payout (net 14,000, next one Apr 14 2028), rent on the 1st."""
    user, checking, mm, savings = _seed_user_and_accounts(db, name)
    checking.current_balance = Decimal("1000")
    _seed_plan(db, user, checking, month=4, day=15, fixed_gross="20000", year=2027)
    plan = db.query(models.BonusPlan).filter_by(user_id=user.id).one()
    db.add(models.BonusPlanYear(plan_id=plan.id, year=2028, gross_amount=Decimal("20000")))
    if Decimal(rent) > 0:
        db.add(models.RecurringItem(
            user_id=user.id, account_id=checking.id, name="Rent", amount=Decimal(rent),
            type=models.RecurringType.expense, frequency=models.RecurringFrequency.monthly,
            day_of_month=1, start_date=rent_start))
    db.commit()
    _add_steps(db, user, steps_fn(checking, mm, savings))
    return user, checking, mm, savings


def _low_after(db, user, checking, a=BONUS_DAY, b=NEXT_BONUS_DAY):
    entries = build_forecast(db, user.id, checking.id, a, b - date.resolution)
    return min(e.projected_balance for e in entries)


def _spy_build_forecast(monkeypatch):
    real = fe.build_forecast
    calls: list[tuple[bool, int]] = []  # (size_keep_steps, nesting depth)
    depth = [0]

    def spy(*a, **kw):
        calls.append((kw.get("size_keep_steps", True), depth[0]))
        depth[0] += 1
        try:
            return real(*a, **kw)
        finally:
            depth[0] -= 1

    monkeypatch.setattr(fe, "build_forecast", spy)
    return calls


def _two_bonus_years_user(db, name):
    user, checking, mm, savings = _seed_user_and_accounts(db, name)
    checking.current_balance = Decimal("1000")
    for m in (3, 9):
        _, plan = _seed_plan(db, user, checking, month=m, day=15, fixed_gross="20000", year=2027)
        for y in range(2028, 2032):
            db.add(models.BonusPlanYear(plan_id=plan.id, year=y, gross_amount=Decimal("20000")))
    db.add(models.RecurringItem(
        user_id=user.id, account_id=checking.id, name="Rent", amount=Decimal("300"),
        type=models.RecurringType.expense, frequency=models.RecurringFrequency.monthly,
        day_of_month=1, start_date=date(2027, 1, 1)))
    db.commit()
    _add_steps(db, user, [
        _step(mm.id, "fixed", Decimal("5000")), _step(checking.id, "keep", None, Decimal("1000")),
        _step(savings.id, "rest", None, Decimal("1000")),
    ])
    prop = ScenarioProposal(expenses=(models.PlannedExpense(
        id=-1, user_id=user.id, name="x", amount=Decimal("10"),
        expected_date=date(2027, 1, 20), account_id=checking.id),))
    return user, checking, prop


# I1: cost

def test_a_dry_run_never_sizes_a_keep_step_not_even_in_its_bridge(db_session, monkeypatch):
    user, checking, mm, savings, _ = _scenario(db_session, "c1")
    calls = _spy_build_forecast(monkeypatch)
    # A window that starts after the horizon, so the dry run has a bridge.
    build_forecast(db_session, user.id, checking.id, date(2028, 1, 1), date(2028, 2, 1))
    nested = [flag for flag, depth in calls if depth > 0]
    assert nested, "the walk must have made nested (bridge/dry-run) walks"
    # Everything below the outermost walk is a dry run or the bridge of one.
    dry_run_children = [flag for flag, depth in calls if depth >= 2]
    assert dry_run_children, "a dry run's own bridge is a depth-2 walk"
    assert set(dry_run_children) == {False}


def test_scenario_walks_cost_a_linear_number_of_dry_runs(db_session, monkeypatch):
    user, checking, prop = _two_bonus_years_user(db_session, "c2")
    calls = _spy_build_forecast(monkeypatch)
    build_quarters(db_session, user.id, checking.id, 2030, proposal=prop)
    dry_runs = sum(1 for flag, _ in calls if flag is False)
    # 8 payouts (2 a year, 2027-2030), one dry run + its bridge each. It was 257 (exponential).
    assert dry_runs <= 24, f"{dry_runs} dry runs"


def test_a_scenario_walk_reuses_the_memo_for_the_same_proposal(db_session, monkeypatch):
    user, checking, prop = _two_bonus_years_user(db_session, "c3")
    build_quarters(db_session, user.id, checking.id, 2028, proposal=prop)
    calls = _spy_build_forecast(monkeypatch)
    build_quarters(db_session, user.id, checking.id, 2028, proposal=prop)
    assert sum(1 for flag, _ in calls if flag is False) == 0, "same proposal object: sized once"


def test_a_different_proposal_is_sized_afresh(db_session, monkeypatch):
    user, checking, prop = _two_bonus_years_user(db_session, "c4")
    other = ScenarioProposal(expenses=(models.PlannedExpense(
        id=-2, user_id=user.id, name="y", amount=Decimal("4000"),
        expected_date=date(2027, 6, 20), account_id=checking.id),))
    first = allocation_transfers(db_session, user, date(2027, 1, 1), date(2027, 12, 31), proposal=prop)
    second = allocation_transfers(db_session, user, date(2027, 1, 1), date(2027, 12, 31), proposal=other)
    assert first != second, "a $4,000 scenario expense must change what is kept"


# I2: the money staying in checking rises by the need

def test_percent_step_after_keep_shrinks_so_the_low_is_covered(db_session):
    user, checking, mm, savings = _custom(db_session, "g1", rent="500", steps_fn=lambda c, mm, s: [
        _step(mm.id, "fixed", Decimal("5000")), _step(c.id, "keep", None, Decimal("1000")),
        _step(s.id, "percent", Decimal("30"))])
    result = allocation_transfers(db_session, user, date(2027, 1, 1), date(2027, 12, 31))
    # 30% of 14,000 = 4,200 would leave 4,800 in checking with or without the
    # keep step; the low (1,000 + 4,800 - 6,000 = -200) needs 1,200 more.
    assert _to(result, BONUS_DAY, savings.id) == Decimal("3000.00")
    assert _low_after(db_session, user, checking) >= cushion_for(user)


def test_rest_rounding_coarser_than_the_keep_rounding_still_covers_the_low(db_session):
    user, checking, mm, savings = _custom(db_session, "g2", rent="300", steps_fn=lambda c, mm, s: [
        _step(mm.id, "fixed", Decimal("5500")), _step(c.id, "keep", None, Decimal("100")),
        _step(s.id, "rest", None, Decimal("1000"))])
    result = allocation_transfers(db_session, user, date(2027, 1, 1), date(2027, 12, 31))
    # Without the keep step the rest takes 8,000 (500 stays); the low needs 3,100 more.
    # Holding back 3,100 alone moves the rest to 5,000 (3,500 stays: only +3,000).
    assert _to(result, BONUS_DAY, savings.id) == Decimal("4000.00")
    assert _low_after(db_session, user, checking) >= cushion_for(user)


def test_a_bonus_too_small_to_cover_the_need_moves_nothing_after_the_keep(db_session):
    user, checking, mm, savings = _custom(db_session, "g3", rent="800", steps_fn=lambda c, mm, s: [
        _step(mm.id, "fixed", Decimal("5000")), _step(c.id, "keep", None, Decimal("1000")),
        _step(s.id, "percent", Decimal("30"))])
    result = allocation_transfers(db_session, user, date(2027, 1, 1), date(2027, 12, 31))
    assert _to(result, BONUS_DAY, savings.id) == Decimal("0")
    assert _to(result, BONUS_DAY, mm.id) == Decimal("5000.00"), "earlier steps are never cut"


def test_split_bonus_with_a_need_cuts_later_legs_last_step_first_by_their_rounding():
    steps = [_step(MM, "fixed", Decimal("5000")), _keep(0), _step(3, "percent", Decimal("20"), Decimal("500")),
             _step(SAV, "rest", round_to=Decimal("1000"))]
    # total 14,000: fixed 5,000; no keep: percent 2,800 -> 2,500, rest 6,500 -> 6,000, stays 500.
    base = split_bonus(Decimal("14000"), steps, None, None)
    assert base == [(MM, Decimal("5000.00")), (3, Decimal("2500.00")), (SAV, Decimal("6000.00"))]
    # Reserve 100 (rounds away in the rest step) but a need of 1,200: the rest is cut first, up to its 1,000.
    cut = split_bonus(Decimal("14000"), steps, None, None, {KEEP_ID: Decimal("100")}, {KEEP_ID: Decimal("1200")})
    assert cut == [(MM, Decimal("5000.00")), (3, Decimal("2500.00")), (SAV, Decimal("4000.00"))]
    # stays: 500 -> 2,500 (+2,000) >= 1,200 (the last cut overshoots because the rest rounds to 1,000)


def test_split_bonus_without_a_need_is_unchanged():
    steps = [_step(MM, "fixed", Decimal("5000")), _keep(0), _step(SAV, "rest", round_to=Decimal("1000"))]
    assert split_bonus(Decimal("14000"), steps, None, None, {KEEP_ID: Decimal("4000")}) == [
        (MM, Decimal("5000.00")), (SAV, Decimal("5000.00"))]


# I3: an honest preview

def test_preview_not_needed_reports_zero_kept_and_the_leftover(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "v1", bill="0")
    p = next_payout_preview(db_session, user, today=date(2027, 1, 10))
    assert p.keep.reason == "not_needed"
    assert p.keep.need == Decimal("0") and p.keep.amount == Decimal("0")
    assert p.keep.leftover == p.stays == Decimal("0.00")


def test_preview_covered_reports_need_kept_and_leftover(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "v2")
    p = next_payout_preview(db_session, user, today=date(2027, 1, 10))
    assert p.keep.reason == "covered"
    assert p.keep.need == Decimal("3600.00")
    assert p.keep.amount == Decimal("4000.00")
    assert p.keep.leftover == Decimal("0.00")
    assert p.stays == Decimal("4000.00")


def test_preview_partial_when_the_bonus_cannot_cover_the_need(db_session):
    user, checking, mm, savings = _custom(db_session, "v3", rent="800", steps_fn=lambda c, mm, s: [
        _step(mm.id, "fixed", Decimal("5000")), _step(c.id, "keep", None, Decimal("1000")),
        _step(s.id, "rest", None, Decimal("1000"))])
    p = next_payout_preview(db_session, user, today=date(2027, 1, 10))
    assert p.keep.reason == "partial"
    assert p.keep.need == Decimal("9600.00")
    assert p.keep.amount == Decimal("9000.00"), "everything after the fixed step"
    assert p.keep.still_needed == Decimal("600.00"), "need 9,600 less the 9,000 kept"


def test_preview_shortfall_rule_keeps_nothing(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "v4")
    user.bonus_shortfall_account_id = savings.id
    user.bonus_shortfall_round_to = Decimal("1000")
    step = db_session.query(models.BonusAllocationStep).filter_by(user_id=user.id, kind="fixed").one()
    step.value = Decimal("25000")
    db_session.commit()
    p = next_payout_preview(db_session, user, today=date(2027, 1, 10))
    assert p.keep.reason == "shortfall_rule"
    assert p.keep.amount == Decimal("0")
    assert p.keep.still_needed == Decimal("0")


def test_preview_amount_counts_the_leftover_the_rounding_gained(db_session):
    user, checking, mm, savings = _custom(db_session, "v5", rent="300", steps_fn=lambda c, mm, s: [
        _step(mm.id, "fixed", Decimal("5500")), _step(c.id, "keep", None, Decimal("100")),
        _step(s.id, "rest", None, Decimal("1000"))])
    p = next_payout_preview(db_session, user, today=date(2027, 1, 10))
    # Kept money = what stays in checking beyond the no-keep split: 4,500 - 500.
    assert p.keep.reason == "covered" and p.keep.need == Decimal("3100.00")
    assert p.keep.amount == Decimal("4000.00")
    assert p.keep.leftover == Decimal("500.00")
    assert p.stays == Decimal("4500.00")


def test_preview_endpoint_returns_need_reason_and_leftover(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "v6")
    db_session.query(models.BonusAllocationStep).filter_by(user_id=user.id).delete()
    db_session.commit()
    body = {"steps": [
        {"account_id": mm.id, "kind": "fixed", "value": "5000"},
        {"account_id": checking.id, "kind": "keep", "round_to": "1000"},
        {"account_id": savings.id, "kind": "rest", "round_to": "1000"},
    ]}
    data = _client(db_session, user).post("/bonus-plans/allocation/preview", json=body).json()
    assert data["keep"]["reason"] == "covered"
    assert Decimal(data["keep"]["need"]) == Decimal("3600.00")
    assert Decimal(data["keep"]["leftover"]) == Decimal("0.00")
    assert Decimal(data["keep"]["still_needed"]) == Decimal("0.00"), "covered: nothing is still missing"


# Minor: pin behavior the first wave left unguarded

def test_a_bill_on_the_payout_day_counts_toward_the_low(db_session):
    user, checking, mm, savings = _custom(db_session, "m1", rent="0", steps_fn=lambda c, mm, s: [
        _step(mm.id, "fixed", Decimal("5000")), _step(c.id, "keep", None, Decimal("1000")),
        _step(s.id, "rest", None, Decimal("1000"))])
    db_session.add(models.RecurringItem(
        user_id=user.id, account_id=checking.id, name="Roof", amount=Decimal("4000"),
        type=models.RecurringType.expense, frequency=models.RecurringFrequency.yearly,
        month_of_year=4, day_of_month=15, start_date=date(2027, 4, 15), end_date=date(2027, 4, 15)))
    db_session.commit()
    p = next_payout_preview(db_session, user, today=date(2027, 1, 10))
    assert p.keep.low_date == BONUS_DAY, "the payout day itself is in the sized range"
    assert p.keep.low_amount == Decimal("-3000.00")


def test_the_memo_key_includes_the_overrides(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "m2")
    rent = db_session.query(models.RecurringItem).filter_by(user_id=user.id, name="Rent").one()
    window = (date(2027, 1, 1), date(2027, 12, 31))
    plain = _to(allocation_transfers(db_session, user, *window), BONUS_DAY, savings.id)
    bigger = _to(allocation_transfers(
        db_session, user, *window, overrides=[{"recurring_item_id": rent.id, "amount_delta": "100"}]),
        BONUS_DAY, savings.id)
    assert plain != bigger, "a scenario override must not reuse the plain reserve"
    assert _to(allocation_transfers(db_session, user, *window), BONUS_DAY, savings.id) == plain


def test_a_flush_without_a_commit_drops_the_memo(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "m3")
    window = (date(2027, 1, 1), date(2027, 12, 31))
    assert _to(allocation_transfers(db_session, user, *window), BONUS_DAY, savings.id) == Decimal("5000.00")
    rent = db_session.query(models.RecurringItem).filter_by(user_id=user.id, name="Rent").one()
    rent.amount = Decimal("100")
    db_session.flush()
    assert _to(allocation_transfers(db_session, user, *window), BONUS_DAY, savings.id) == Decimal("7000.00")


def test_a_weekend_shifted_next_payout_ends_the_window_the_day_before_the_friday(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "m4")
    # Next payout is Sat Apr 15 2028, paid Fri Apr 14. A bill on the 14th belongs to the next payout's range.
    db_session.add(models.RecurringItem(
        user_id=user.id, account_id=checking.id, name="Tax", amount=Decimal("5000"),
        type=models.RecurringType.expense, frequency=models.RecurringFrequency.yearly,
        month_of_year=4, day_of_month=14, start_date=date(2028, 4, 14), end_date=date(2028, 4, 14)))
    db_session.commit()
    p = next_payout_preview(db_session, user, today=date(2027, 1, 10))
    assert p.keep.amount == Decimal("4000.00")
    assert p.keep.low_date == date(2028, 3, 31)


def test_two_consecutive_keep_payouts_are_each_sized_to_their_own_range(db_session):
    user, checking, mm, savings, _ = _scenario(db_session, "m5")
    _seed_plan(db_session, user, checking, month=10, day=15, fixed_gross="20000", year=2027)
    result = allocation_transfers(db_session, user, date(2027, 1, 1), date(2027, 12, 31))
    oct_day = date(2027, 10, 15)
    # April: rents May-Oct (6 x 300) -> low -800 -> need 1,800 -> keep 2,000.
    assert _to(result, BONUS_DAY, savings.id) == Decimal("7000.00")
    # October's dry run starts from the balance the real walk has: April's
    # 2,000 reserve is in it. 1,000 + 2,000 - 6 rents = 1,200 on Oct 15, then
    # 6 rents (Nov-Apr) -> low -600 -> need 1,600 -> keep 2,000.
    assert _to(result, oct_day, savings.id) == Decimal("7000.00")
    assert _low_after(db_session, user, checking, BONUS_DAY, oct_day) >= cushion_for(user)
    assert _low_after(db_session, user, checking, oct_day, NEXT_BONUS_DAY) >= cushion_for(user)


def _yearly_scenario(db, name):
    """Payouts Apr 15 2027, Apr 14 2028, Apr 13 2029; 300 rent on the 1st."""
    user, checking, mm, savings, _ = _scenario(db, name)
    plan = db.query(models.BonusPlan).filter_by(user_id=user.id).one()
    for y in (2029, 2030):
        db.add(models.BonusPlanYear(plan_id=plan.id, year=y, gross_amount=Decimal("20000")))
    db.commit()
    return user, checking, mm, savings


def test_a_later_payout_is_sized_from_the_balance_the_real_walk_has(db_session):
    user, checking, mm, savings = _yearly_scenario(db_session, "y1")
    second = date(2028, 4, 14)
    third = date(2029, 4, 13)
    result = allocation_transfers(db_session, user, date(2027, 1, 1), date(2028, 12, 31))
    # Year 1 is unchanged: low -2,600 -> need 3,600 -> keep 4,000.
    assert _to(result, BONUS_DAY, savings.id) == Decimal("5000.00")
    # Year 2: 1,000 + 4,000 - 12 rents = 1,400 on Apr 14 2028, low 1,400 - 3,600
    # = -2,200 -> need 3,200 -> keep 4,000 (was 8,000: year 1's reserve ignored).
    assert _to(result, second, savings.id) == Decimal("5000.00")
    cushion = cushion_for(user)
    low1 = _low_after(db_session, user, checking, BONUS_DAY, second)
    low2 = _low_after(db_session, user, checking, second, third)
    step = Decimal("1000")
    assert cushion <= low1 <= cushion + step
    assert cushion <= low2 <= cushion + step, "year 2 over-reserved by roughly year 1's reserve"


def test_consecutive_payouts_are_sized_once_each(db_session, monkeypatch):
    user, checking, mm, savings = _yearly_scenario(db_session, "y2")
    calls = _spy_build_forecast(monkeypatch)
    allocation_transfers(db_session, user, date(2027, 1, 1), date(2029, 12, 31))
    dry_runs = sum(1 for flag, _ in calls if flag is False)
    # 3 payouts, one dry run + its bridge each; nothing is sized twice.
    assert dry_runs <= 6, f"{dry_runs} dry runs"
