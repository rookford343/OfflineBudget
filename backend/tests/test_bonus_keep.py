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
    assert first == 1, "one dry run for the one payout in the window"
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

