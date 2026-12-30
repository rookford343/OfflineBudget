from datetime import date, date as date_type, datetime
from decimal import Decimal
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, computed_field, field_serializer, field_validator, model_validator
from backend import models
from backend.services.cushion import DEFAULT_CUSHION
from backend.services.redact import redact_secrets
from backend.models import AccountType, CategoryType, RecurringType, ImportFormat, UserRole, RecurringFrequency, RuleField, RulePatternType, RuleAction, BankConnectionStatus, PlannedTransferStatus, VerificationFeature, VerificationFlagStatus, PlannedDirection


# ── Calculation explanations ("How is this calculated?") ─────────────────────
# Built by services/explain.py from the same variables a calculator used, so
# the receipt a user sees can be replayed to the exact displayed value.

class ExplainChild(BaseModel):
    label: str
    amount: Decimal          # signed: a deduction inside its parent is negative
    note: Optional[str] = None


class ExplainRow(BaseModel):
    op: Literal["start", "add", "subtract", "divide", "result"]
    label: str
    amount: Decimal          # for "divide": the exact divisor, never rounded
    note: Optional[str] = None
    children: list[ExplainChild] = []
    # Additional child rows that are purely descriptive -- e.g. the card
    # payment/estimate lines behind a lowest-point figure. Deliberately kept
    # OUT of `children` (whose amounts must sum to `amount`, enforced by
    # explain.children_consistent) because these don't: they're a receipt
    # for what's driving the number, not an arithmetic breakdown of it.
    informational_children: list[ExplainChild] = []


class Explanation(BaseModel):
    title: str
    result: Decimal
    rows: list[ExplainRow]


# ── Auth ──────────────────────────────────────────────────────────────────────

class UserCreate(BaseModel):
    username: str
    password: str
    display_name: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    display_name: str
    role: UserRole = UserRole.admin
    created_at: datetime
    email: Optional[str] = None
    ss_gross_per_paycheck: Optional[Decimal] = None
    ss_wage_base: Optional[Decimal] = None
    ss_bonus_ytd: Optional[Decimal] = None
    ss_withheld_ytd: Optional[Decimal] = None
    ss_withheld_ytd_as_of: Optional[date] = None
    debug_capture_raw_bank_data: bool = False
    tax_filing_status: Optional[str] = None
    tax_state: Optional[str] = None
    annual_salary: Optional[Decimal] = None
    annual_salary_year: Optional[int] = None
    annual_raise_pct: Optional[Decimal] = None
    other_income: Optional[Decimal] = None
    federal_withholding_ytd: Optional[Decimal] = None
    state_withholding_ytd: Optional[Decimal] = None
    federal_withheld_per_paycheck: Optional[Decimal] = None
    state_withheld_per_paycheck: Optional[Decimal] = None
    pretax_per_paycheck: Optional[Decimal] = None
    tax_withholding_as_of: Optional[date] = None
    itemized_mortgage_interest: Optional[Decimal] = None
    itemized_donations: Optional[Decimal] = None
    itemized_salt: Optional[Decimal] = None
    itemized_property_tax: Optional[Decimal] = None
    itemized_other: Optional[Decimal] = None
    transfer_increment: Optional[Decimal] = None
    safety_cushion: Optional[Decimal] = None
    savings_strategy: Optional[str] = None
    budget_carry_forward: Optional[bool] = None

    # The cushion actually in force (the raw setting, else the default), so
    # the frontend never re-implements the default. `safety_cushion` above
    # stays the raw nullable setting for the Preferences input.
    @computed_field
    @property
    def safety_cushion_effective(self) -> Decimal:
        return self.safety_cushion if self.safety_cushion is not None else DEFAULT_CUSHION



class UserUpdate(BaseModel):
    display_name: Optional[str] = None
    email: Optional[str] = None
    ss_gross_per_paycheck: Optional[Decimal] = None
    ss_wage_base: Optional[Decimal] = None
    ss_bonus_ytd: Optional[Decimal] = None
    ss_withheld_ytd: Optional[Decimal] = None
    ss_withheld_ytd_as_of: Optional[date] = None
    debug_capture_raw_bank_data: Optional[bool] = None
    tax_filing_status: Optional[str] = None
    tax_state: Optional[str] = None
    annual_salary: Optional[Decimal] = None
    annual_salary_year: Optional[int] = None
    annual_raise_pct: Optional[Decimal] = None
    other_income: Optional[Decimal] = None
    federal_withholding_ytd: Optional[Decimal] = None
    state_withholding_ytd: Optional[Decimal] = None
    federal_withheld_per_paycheck: Optional[Decimal] = None
    state_withheld_per_paycheck: Optional[Decimal] = None
    pretax_per_paycheck: Optional[Decimal] = None
    tax_withholding_as_of: Optional[date] = None
    itemized_mortgage_interest: Optional[Decimal] = None
    itemized_donations: Optional[Decimal] = None
    itemized_salt: Optional[Decimal] = None
    itemized_property_tax: Optional[Decimal] = None
    itemized_other: Optional[Decimal] = None
    transfer_increment: Optional[Decimal] = None
    safety_cushion: Optional[Decimal] = None
    savings_strategy: Optional[str] = None
    budget_carry_forward: Optional[bool] = None

    @field_validator("safety_cushion")
    @classmethod
    def _cushion_not_negative(cls, v):
        # A negative cushion would make the warning fire only after the
        # danger one, so it can never mean anything useful. Null clears it
        # back to the $1,000.00 default.
        if v is not None and v < 0:
            raise ValueError("safety_cushion must be 0 or more")
        return v

    @field_validator("savings_strategy")
    @classmethod
    def _known_strategy(cls, v):
        # An unrecognized value would fall through to the save_monthly branch
        # and silently change the headline number, so reject it at the edge.
        if v is not None and v not in ("save_monthly", "pull_from_savings"):
            raise ValueError("savings_strategy must be save_monthly or pull_from_savings")
        return v

    @field_validator("annual_salary_year")
    @classmethod
    def validate_salary_year(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and not (2000 <= v <= 2100):
            raise ValueError("annual_salary_year must be 2000-2100")
        return v

    @field_validator("annual_raise_pct")
    @classmethod
    def validate_raise(cls, v: Optional[Decimal]) -> Optional[Decimal]:
        if v is not None and not (0 <= v <= 25):
            raise ValueError("annual_raise_pct must be 0-25")
        return v


class UserPasswordChange(BaseModel):
    current_password: str
    new_password: str


class DeleteAccountRequest(BaseModel):
    password: str


class UserAdminCreate(BaseModel):
    username: str
    password: str
    display_name: str
    role: UserRole = UserRole.viewer
    linked_to_user_id: Optional[int] = None


class UserAdminUpdate(BaseModel):
    role: Optional[UserRole] = None
    is_active: Optional[bool] = None
    display_name: Optional[str] = None
    linked_to_user_id: Optional[int] = None


class AdminPasswordReset(BaseModel):
    new_password: str


class UserAdminOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    display_name: str
    role: UserRole
    is_active: bool
    created_at: datetime
    linked_to_user_id: Optional[int] = None


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105 -- the OAuth2 token type name, not a credential
    user: UserOut


class LoginRequest(BaseModel):
    username: str
    password: str


class ForgotPasswordRequest(BaseModel):
    username: str


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


class ResetPasswordWithCodeRequest(BaseModel):
    username: str
    code: str
    new_password: str


class RecoveryCodeOut(BaseModel):
    code: str
    created_at: datetime


# ── Accounts ──────────────────────────────────────────────────────────────────

class AccountCreate(BaseModel):
    name: str
    type: AccountType
    current_balance: Decimal = Decimal("0")
    currency: str = "USD"
    is_emergency_fund: bool = False
    notes: Optional[str] = None


class AccountUpdate(BaseModel):
    name: Optional[str] = None
    current_balance: Optional[Decimal] = None
    low_balance_threshold: Optional[Decimal] = None
    interest_rate: Optional[Decimal] = None
    notes: Optional[str] = None
    is_active: Optional[bool] = None
    is_emergency_fund: Optional[bool] = None


class AccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    type: AccountType
    current_balance: Decimal
    currency: str
    low_balance_threshold: Optional[Decimal]
    interest_rate: Optional[Decimal] = None
    is_active: bool
    is_emergency_fund: bool = False
    notes: Optional[str]
    created_at: datetime
    updated_at: datetime


# ── Categories ────────────────────────────────────────────────────────────────

class CategoryCreate(BaseModel):
    name: str
    type: CategoryType
    parent_id: Optional[int] = None
    color: str = "#6366f1"
    icon: Optional[str] = None
    sort_order: int = 0


class CategoryUpdate(BaseModel):
    name: Optional[str] = None
    color: Optional[str] = None
    icon: Optional[str] = None
    sort_order: Optional[int] = None
    parent_id: Optional[int] = None
    tax_deductible: Optional[bool] = None
    recurring_group: Optional[bool] = None


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    parent_id: Optional[int]
    name: str
    type: CategoryType
    color: str
    icon: Optional[str]
    sort_order: int
    tax_deductible: bool = False
    is_discretionary: bool = False
    recurring_group: bool = False
    children: list["CategoryOut"] = []


CategoryOut.model_rebuild()


# ── Household Members ────────────────────────────────────────────────────────

class HouseholdMemberCreate(BaseModel):
    name: str


class HouseholdMemberOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str


# ── Recurring Items ───────────────────────────────────────────────────────────

def _normalize_active_months(v):
    """None stays None; otherwise 1-12, deduped, sorted; empty is an error;
    all twelve means "every month" and is stored as None."""
    if v is None:
        return None
    if not v:
        raise ValueError("active_months must not be empty (use null for every month)")
    if any(not isinstance(m, int) or isinstance(m, bool) or not (1 <= m <= 12) for m in v):
        raise ValueError("active_months entries must be integers 1-12")
    months = sorted(set(v))
    return None if len(months) == 12 else months


class RecurringCreate(BaseModel):
    name: str
    amount: Decimal
    type: RecurringType
    frequency: RecurringFrequency = RecurringFrequency.monthly
    account_id: int
    category_id: Optional[int] = None
    owner_id: Optional[int] = None
    card_id: Optional[int] = None
    day_of_month: int  # 1-31; 0 = last day
    month_of_year: Optional[int] = None  # 1-12 for yearly items
    # Seasonal bills: the months the item runs in (null = every month).
    active_months: Optional[list[int]] = None
    start_date: date
    end_date: Optional[date] = None
    notes: Optional[str] = None
    # The day the real statement usually arrives (e.g. Duke Electric's around
    # the 17th) -- drives services/bill_prompts.py's "Bills to confirm"
    # prompts. None means the item never prompts.
    statement_day: Optional[int] = None
    is_floating: bool = False
    is_essential: bool = True
    # A known future amount change (e.g. a mortgage payment dropping after an
    # escrow re-analysis), scheduled today without retroactively applying to
    # months before it takes effect. Both-or-neither, enforced below.
    pending_amount: Optional[Decimal] = None
    pending_amount_effective_date: Optional[date] = None

    @field_validator("active_months")
    @classmethod
    def validate_active_months(cls, v):
        return _normalize_active_months(v)

    @field_validator("day_of_month")
    @classmethod
    def validate_day(cls, v: int) -> int:
        if not (0 <= v <= 31):
            raise ValueError("day_of_month must be 0 (last day) or 1-31")
        return v

    @field_validator("statement_day")
    @classmethod
    def validate_statement_day(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and not (1 <= v <= 31):
            raise ValueError("statement_day must be None or 1-31")
        return v

    @model_validator(mode="after")
    def _validate_floating_scope(self) -> "RecurringCreate":
        # The checking/card matchers and the skip endpoint only know how to
        # handle a floating item that fires exactly once a month on an
        # expense -- the frontend form already gates the checkbox to
        # type=expense/frequency=monthly, but nothing stopped a direct API
        # call from setting is_floating=True on an income item or a
        # credit_card_payment, or on a weekly/quarterly/yearly item.
        if self.is_floating and (
            self.type != RecurringType.expense
            or self.frequency != RecurringFrequency.monthly
        ):
            raise ValueError("is_floating requires type=expense and frequency=monthly")
        return self

    @model_validator(mode="after")
    def _validate_pending_pair(self) -> "RecurringCreate":
        if (self.pending_amount is None) != (self.pending_amount_effective_date is None):
            raise ValueError(
                "pending_amount and pending_amount_effective_date must both be set or both be None"
            )
        return self


class RecurringUpdate(BaseModel):
    name: Optional[str] = None
    amount: Optional[Decimal] = None
    type: Optional[RecurringType] = None
    frequency: Optional[RecurringFrequency] = None
    account_id: Optional[int] = None
    category_id: Optional[int] = None
    owner_id: Optional[int] = None
    card_id: Optional[int] = None
    day_of_month: Optional[int] = None
    month_of_year: Optional[int] = None
    active_months: Optional[list[int]] = None  # explicit null clears the season
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    is_active: Optional[bool] = None
    include_in_forecast: Optional[bool] = None
    notes: Optional[str] = None
    statement_day: Optional[int] = None
    amount_varies: Optional[bool] = None
    is_floating: Optional[bool] = None
    is_essential: Optional[bool] = None
    pending_amount: Optional[Decimal] = None
    pending_amount_effective_date: Optional[date] = None

    @field_validator("active_months")
    @classmethod
    def validate_active_months(cls, v):
        return _normalize_active_months(v)

    @field_validator("statement_day")
    @classmethod
    def validate_statement_day(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and not (1 <= v <= 31):
            raise ValueError("statement_day must be None or 1-31")
        return v


class RecurringOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    account_id: int
    category_id: Optional[int]
    owner_id: Optional[int] = None
    card_id: Optional[int] = None
    name: str
    amount: Decimal
    type: RecurringType
    frequency: RecurringFrequency
    day_of_month: int
    month_of_year: Optional[int]
    # Stored as "4,5,...,11" (models.RecurringItem.active_months); null = every month.
    active_months: Optional[list[int]] = None
    start_date: date
    end_date: Optional[date]
    is_active: bool
    include_in_forecast: bool = True
    notes: Optional[str]
    statement_day: Optional[int] = None
    amount_varies: bool = False
    is_floating: bool = False
    is_essential: bool = True
    pending_amount: Optional[Decimal] = None
    pending_amount_effective_date: Optional[date] = None

    @field_validator("active_months", mode="before")
    @classmethod
    def _active_months_from_column(cls, v):
        if isinstance(v, str):
            return sorted(int(m) for m in v.split(",") if m.strip())
        return v


class UpcomingBillOut(BaseModel):
    """One row in the Dashboard's Upcoming Bills card: GET /recurring/upcoming.

    due_date is the item's real next fire date (summary_generator's
    _next_fire_date, honouring frequency/start/end/month_of_year), not
    day_of_month alone. amount substitutes the confirmed BillAmountOverride
    for this exact (item, due_date) pair when one exists -- estimated_amount
    always stays the item's own planning amount so the UI can show both.
    """
    recurring_item_id: int
    name: str
    due_date: date
    amount: Decimal
    estimated_amount: Decimal
    is_actual: bool
    card_id: Optional[int] = None
    # A card bill whose real charge already arrived on its card before its
    # date: listed, marked charged, and not still due.
    charged_early: bool = False
    charged_on: Optional[date] = None


class RecurringBreakdownItem(BaseModel):
    """One recurring item, normalized to what it costs per month."""
    id: int
    name: str
    amount: Decimal
    type: RecurringType
    frequency: RecurringFrequency
    # amount restated as a monthly rate: a yearly bill is a twelfth of itself
    # here, unlike services/month_base (Recurring summary, Dashboard
    # Leftover), which charges a yearly bill in full in its own month.
    # Different questions: "what does this cost me per month, on average" vs.
    # "what hits this particular month".
    monthly_equivalent: Decimal
    end_date: Optional[date]
    # Whole months from today until end_date; 0 once the end date has passed.
    months_remaining: Optional[int]


class RecurringCategoryNode(BaseModel):
    """A child category (e.g. Groceries) filed under a top-level group,
    with the bills filed directly on it."""
    category_id: int
    category_name: str
    monthly: Decimal
    items: list[RecurringBreakdownItem]


class RecurringCategoryGroup(BaseModel):
    """A top-level category (e.g. Necessities, Wants, Charity) -- the
    "group" in the group -> category -> bill rollup on the Recurring page.

    `items` holds bills filed directly on the group itself (no child
    category); bills filed on a child category live on that node instead.
    `group_id` is None only for the synthetic "Unclassified" group, which
    collects bills with no category or a category that isn't the user's own
    -- included only when it actually has items.
    """
    group_id: Optional[int]
    group_name: str
    monthly: Decimal
    categories: list[RecurringCategoryNode]
    items: list[RecurringBreakdownItem]


class RecurringOwnerGroup(BaseModel):
    """One owner bucket -- a HouseholdMember, or the synthetic "Family" bucket
    for owner_id=None -- the "who does this spending belong to" axis of the
    Recurring page's rollups. Independent from by_category: this groups the
    same items along a different dimension, not a merge of the two.

    owner_id is None only for Family, which includes every item with no
    explicit owner -- plus, defensively, any item whose owner_id points at a
    household member that's since been deleted or belongs to a different
    user (shouldn't happen given the delete guard on DELETE
    /household-members/{id}, but falls back to Family rather than dropping
    the item or crashing if it ever does). Included only when it actually
    has items, same convention as by_category's Unclassified.
    """
    owner_id: Optional[int]
    owner_name: str
    monthly: Decimal
    items: list[RecurringBreakdownItem]


class RecurringListGroup(BaseModel):
    """A flagged top-level category's bills within one Recurring list."""
    list: Literal["checking", "card"]
    category_id: int
    name: str
    monthly: Decimal
    item_ids: list[int]


class RecurringBreakdown(BaseModel):
    """Recurring commitments split by whether they ever stop.

    Ongoing is what life costs indefinitely; ending is temporary and rolls
    off on a known date, so a long-range forecast that treats the two the
    same overstates the future.
    """
    ongoing: list[RecurringBreakdownItem]
    # Soonest roll-off first -- the list doubles as the expiration timeline.
    ending: list[RecurringBreakdownItem]
    # Paused items, listed so the page can show their monthly equivalent. They
    # never feed any total here.
    inactive: list[RecurringBreakdownItem] = []
    # Expenses only: income is not burn.
    ongoing_monthly: Decimal
    ending_monthly: Decimal
    # Sums below feed the Recurring page's summary strip. Unlike
    # ongoing_monthly/ending_monthly, these ignore whether an item ever
    # rolls off -- they answer "what does income/spending look like per
    # month right now", not "what's permanent vs temporary".
    income_monthly: Decimal
    # Active expense items only -- credit_card_payment is excluded because it
    # pays off card charges already counted elsewhere, and including it would
    # double-count that spending.
    expense_monthly: Decimal
    # Active expense items only, grouped group -> category -> bill for the
    # Recurring page's "By category" rollup. Sorted by monthly descending at
    # every level, with a trailing Unclassified group always last.
    by_category: list[RecurringCategoryGroup]
    # Active expense items only, grouped owner -> bill (one level deep, no
    # nested category layer) for the Recurring page's "By owner" rollup.
    # Sorted by monthly descending, with the Family bucket always trailing --
    # same placement reasoning as by_category's Unclassified: Family is the
    # default/fallback bucket every item starts in, not a deliberately
    # chosen grouping, so it trails the named owners instead of competing
    # with them for the top spot.
    by_owner: list[RecurringOwnerGroup]
    # Active expense items only, grouped account/card -> category -> bill for
    # the Recurring page's "By account" rollup. group_id/group_name is an
    # account.id/account.name, or a card.id/card.name when the item carries a
    # card_id (a card charge groups under the card, not the checking account
    # that pays it off). Sorted by monthly descending at every level, same as
    # by_category. No synthetic catch-all bucket here (unlike by_category's
    # Unclassified/by_owner's Family) -- account_id is required on every item,
    # so a bucket is only ever emitted once it has at least one item, and an
    # account/card with zero recurring items never produces an empty one.
    by_account: list[RecurringCategoryGroup]
    # Active expense items filed under a recurring_group category (the
    # item's own category, no parent rollup), split by list: "checking" when card_id is
    # null, else "card". Checking first, then monthly descending.
    list_groups: list[RecurringListGroup] = []


# ── Contingency planning ──────────────────────────────────────────────────────
# Floor/surplus/cut-list for "what if income stopped" scenarios. See
# routers/recurring.py's get_contingency for how each field is computed.

class ContingencyCutItem(BaseModel):
    id: int
    name: str
    monthly_equivalent: Decimal
    is_paused: bool


class ContingencyPlan(BaseModel):
    # Essential recurring expenses' monthly total (plus the Groceries budget
    # allocation) times 3 -- the minimum monthly burn a scenario must be able
    # to sustain.
    floor: Decimal
    emergency_fund_balance: Decimal
    # emergency_fund_balance - floor. Negative means the fund can't cover
    # three months of essential burn.
    surplus: Decimal
    # Non-essential active expense items, sorted by monthly_equivalent
    # descending -- what a scenario can pause to close a shortfall.
    cut_list: list[ContingencyCutItem]


# ── Month Summary ─────────────────────────────────────────────────────────────
# Real (not averaged) totals for one calendar month, built by walking every day
# of the month through forecast_engine._fires_on -- see services/month_summary.py.
# Unlike RecurringBreakdown's monthly_equivalent (a per-item "what this costs
# per month" figure, zero in a seasonal bill's off month), this is "what actually hits this specific
# month": a yearly bill counts in full only in its firing month, a biweekly
# item counts once per real occurrence, and so on.

class MonthIncomeOccurrence(BaseModel):
    recurring_item_id: int
    name: str
    date: date
    amount: Decimal          # includes ss_boost
    # Social Security no longer withheld once the wage base is met: the
    # crossing paycheck gets part of it, every later one this year all of it.
    ss_boost: Decimal = Decimal("0")


class MonthlyBillOccurrence(BaseModel):
    """One occurrence of a monthly/weekly/biweekly expense item this month."""
    recurring_item_id: int
    name: str
    date: date
    amount: Decimal
    overridden: bool
    card_id: Optional[int] = None


class PeriodicDueOccurrence(BaseModel):
    """One occurrence of a quarterly/yearly expense item firing this month."""
    recurring_item_id: int
    name: str
    frequency: RecurringFrequency
    date: date
    amount: Decimal
    overridden: bool
    card_id: Optional[int] = None


class OneOffOccurrence(BaseModel):
    planned_expense_id: int
    name: str
    date: date
    amount: Decimal
    direction: PlannedDirection
    settled: bool
    card_id: Optional[int] = None


class MonthSummaryOut(BaseModel):
    year: int
    month: int
    income_items: list[MonthIncomeOccurrence]
    income_total: Decimal                # includes ss_boost_total
    ss_boost_total: Decimal = Decimal("0")
    monthly_bills: list[MonthlyBillOccurrence]
    monthly_bills_total: Decimal
    periodic_due: list[PeriodicDueOccurrence]
    periodic_total: Decimal
    # monthly_bills_total + periodic_total -- credit_card_payment items never
    # contribute: they pay off card charges already counted elsewhere.
    expense_total: Decimal
    one_offs: list[OneOffOccurrence]
    one_off_out_total: Decimal
    one_off_in_total: Decimal
    # income_total - expense_total - one_off_out_total + one_off_in_total:
    # what the Budget page's Committed list reconciles to.
    left_over_before_budgets: Decimal = Decimal("0")
    savings_budget: Decimal = Decimal("0")
    # savings_budget, or 0 under the "pull_from_savings" strategy.
    committed_savings: Decimal = Decimal("0")
    groceries_budget: Decimal = Decimal("0")
    # left_over_before_budgets - committed_savings - groceries_budget -- the
    # Dashboard's Household Snapshot Leftover for the same month, to the cent
    # (both come from services/month_base.build_month_base).
    left_over: Decimal
    # Receipts for the headline numbers, keyed "expense_total" and "left_over".
    explain: dict[str, Explanation] = {}


# ── Transactions ──────────────────────────────────────────────────────────────

class TransactionCreate(BaseModel):
    account_id: int
    category_id: Optional[int] = None
    recurring_item_id: Optional[int] = None
    date: date
    amount: Decimal  # positive=credit, negative=debit
    description: str
    notes: Optional[str] = None


class TransactionUpdate(BaseModel):
    category_id: Optional[int] = None
    date: Optional[date] = None
    amount: Optional[Decimal] = None
    description: Optional[str] = None
    notes: Optional[str] = None
    recurring_item_id: Optional[int] = None


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    account_id: int
    category_id: Optional[int]
    recurring_item_id: Optional[int]
    date: date
    amount: Decimal
    description: str
    notes: Optional[str]
    is_actual: bool
    source: str
    external_id: Optional[str] = None
    created_at: datetime


# ── Forecast ──────────────────────────────────────────────────────────────────

class ForecastTransaction(BaseModel):
    name: str
    amount: Decimal
    type: str  # "income" | "expense" | "credit_card_payment"
    category_name: Optional[str]
    is_actual: bool
    is_planned: bool = False
    is_cc_payment: bool = False
    # True only on the payoff of an already-statemented balance -- the amount
    # is known and the date is fixed, so the user treats it as locked in rather
    # than forecast ("8/25 is locked in and typically does not change unless a
    # refund happens", 2026-08-14). Estimated payoffs for later cycles are
    # is_cc_payment but NOT locked: they are still in flux.
    is_cc_locked: bool = False
    # The card a "CC Payment"/"CC Estimate" line pays (its own id, not its
    # name: two active cards can share a name). None on every other line.
    card_id: Optional[int] = None
    is_transfer: bool = False
    is_planned_transfer: bool = False
    recurring_item_id: Optional[int] = None
    transaction_id: Optional[int] = None
    # True on a projected paycheck that includes the SS wage-base boost. Lets
    # the frontend show the real crossing date instead of re-deriving one --
    # see forecast_engine.py's ss_boost comment for why a client-side estimate
    # drifted from this by two months.
    is_ss_boosted: bool = False
    # A bank-reported pending card payment (or a hand-marked payment-sent
    # card): real money gone from checking, but not posted yet.
    is_pending: bool = False
    # The breakdown behind a "CC Payment"/"CC Estimate" line's own amount,
    # set at the exact point in build_forecast where that amount is
    # computed -- so a caller (budget_snapshot's lowest-point explain) can
    # describe the figure without re-deriving it or re-running the forecast.
    # Shape is one of:
    #   {"kind": "locked", "due_date": date}
    #   {"kind": "cycle_estimate", "pending": Decimal,
    #    "spent_since_statement": Decimal, "statement_date": date | None,
    #    "subscriptions_before_close": Decimal, "one_offs": Decimal,
    #    "close_date": date | None}
    #    -- "pending" is live pending_charges (known, not yet posted);
    #    "spent_since_statement" is spending already POSTED to the card
    #    since its last statement closed but never itself "pending" --
    #    kept apart because they read very differently in the note
    #    (confirmed live 2026-10-30: the user's Apple Card had $0 pending
    #    and $145.30 carried, and labeling that $145.30 "pending" was wrong).
    #   {"kind": "flat", "monthly_amount": Decimal}
    #   {"kind": "subscription_flat", "monthly_amount": Decimal}
    # None on every other transaction (actuals, planned items, transfers, ...).
    basis: Optional[dict] = None


class ForecastEntry(BaseModel):
    date: date
    projected_balance: Decimal
    transactions: list[ForecastTransaction]
    # A day checkpoint exists for this day and it moved the walked balance by
    # 0.005 or more (the first day of a window always counts). anchor_delta is
    # checkpoint minus walked; None when the day has no checkpoint or is the
    # window's first day.
    anchor_moved: bool = False
    anchor_delta: Optional[Decimal] = None


class CombinedSavingsDay(BaseModel):
    date: date
    balance: Decimal  # every active savings account's projected balance, added up


class ForecastRisk(BaseModel):
    at_risk: bool
    date: Optional[date]
    amount: Optional[Decimal]
    threshold: Decimal
    # The one cushion's split (services/cushion.py): "warning" below the cushion,
    # "danger" below $0. at_risk stays true for both.
    status: Literal["ok", "warning", "danger"] = "ok"
    transfer_triggered: bool = False
    transfer_date: Optional[date] = None
    transfer_amount: Optional[Decimal] = None
    transfer_from: Optional[str] = None
    action_threshold: Optional[Decimal] = None
    suggested_transfer_amount: Optional[Decimal] = None
    suggested_transfer_date: Optional[date] = None
    suggested_transfer_from_account_id: Optional[int] = None
    suggested_transfer_already_planned: bool = False


class BufferTransferRuleCreate(BaseModel):
    from_account_id: int
    to_account_id: int
    action_threshold: Decimal
    target_floor: Decimal
    increment: Decimal = Decimal("1000.00")
    check_day: int = 1

    @field_validator("target_floor")
    @classmethod
    def floor_above_threshold(cls, v, info):
        threshold = info.data.get("action_threshold")
        if threshold is not None and v <= threshold:
            raise ValueError("target_floor must be greater than action_threshold")
        return v

    @field_validator("increment")
    @classmethod
    def increment_positive(cls, v):
        if v <= 0:
            raise ValueError("increment must be greater than 0")
        return v

    @field_validator("check_day")
    @classmethod
    def check_day_in_range(cls, v):
        if not (1 <= v <= 28):
            raise ValueError("check_day must be between 1 and 28")
        return v


class BufferTransferRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    from_account_id: int
    to_account_id: int
    action_threshold: Decimal
    target_floor: Decimal
    increment: Decimal
    check_day: int
    is_active: bool


class CheckingLevelIn(BaseModel):
    """PUT /forecast/checking-level: the one top-up (+ optional sweep) rule
    for `to_account_id`. Ownership/active checks live in the router."""
    from_account_id: int
    to_account_id: int
    action_threshold: Decimal
    target_floor: Decimal
    increment: Decimal = Decimal("1000.00")
    check_day: int = 1
    is_active: bool = True
    sweep_ceiling: Optional[Decimal] = None
    sweep_to_account_id: Optional[int] = None

    @field_validator("increment")
    @classmethod
    def increment_positive(cls, v):
        if v <= 0:
            raise ValueError("increment must be greater than 0")
        return v

    @field_validator("check_day")
    @classmethod
    def check_day_in_range(cls, v):
        if not (1 <= v <= 28):
            raise ValueError("check_day must be between 1 and 28")
        return v

    @model_validator(mode="after")
    def consistent(self):
        if self.from_account_id == self.to_account_id:
            raise ValueError("Top up from a different account than the one being topped up")
        if self.target_floor < self.action_threshold:
            raise ValueError("target_floor must be at least action_threshold")
        if self.sweep_ceiling is not None:
            if self.sweep_ceiling <= self.target_floor:
                raise ValueError("sweep_ceiling must be greater than target_floor")
            if self.sweep_to_account_id is None:
                raise ValueError("sweep_ceiling needs sweep_to_account_id")
        if self.sweep_to_account_id is not None and self.sweep_to_account_id == self.to_account_id:
            raise ValueError("Sweep to a different account than the one being swept")
        return self


class CheckingLevelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    from_account_id: int
    to_account_id: int
    action_threshold: Decimal
    target_floor: Decimal
    increment: Decimal
    check_day: int
    is_active: bool
    sweep_ceiling: Optional[Decimal] = None
    sweep_to_account_id: Optional[int] = None


class QuarterSummary(BaseModel):
    quarter: int
    year: int
    open_balance: Decimal
    close_balance: Decimal
    total_income: Decimal
    total_expenses: Decimal
    net: Decimal
    days: list[ForecastEntry]
    quarter_end_checkpoint: Optional[Decimal] = None
    # Saved balance minus the forecast close (None without a checkpoint), and
    # whether the two disagree by more than a dollar.
    checkpoint_delta: Optional[Decimal] = None
    checkpoint_conflict: bool = False


# ── Budget ────────────────────────────────────────────────────────────────────

class BudgetAllocationCreate(BaseModel):
    category_id: int
    year: int
    month: int  # 0 = all months, 1-12 = specific month
    budgeted_amount: Decimal


class BudgetAllocationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    category_id: int
    year: int
    month: int
    budgeted_amount: Decimal


class BudgetOverviewRow(BaseModel):
    category_id: int
    category_name: str
    parent_id: Optional[int]
    # Needed so the Budget page can drop income rows. Without it "Income" and
    # "Salary / Wages" showed as $9,600.00 budget lines apiece.
    category_type: str = "expense"
    budgeted: Decimal
    actual_checking: Decimal
    actual_cards: Decimal
    actual_total: Decimal
    variance: Decimal  # budgeted - actual (positive = under budget)
    rollover_enabled: bool = False
    rollover_balance: Decimal = Decimal("0")
    # Assignable buckets only carry a month=0 default when the user has turned
    # carry-forward on, so the Budget page needs this to pick which month an
    # edit writes to.
    is_assignable: bool = False


class BillAmountOverrideCreate(BaseModel):
    recurring_item_id: int
    due_date: date
    actual_amount: Decimal
    notes: Optional[str] = None


class BillAmountOverrideOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    recurring_item_id: int
    recurring_item_name: str = ""
    due_date: date
    actual_amount: Decimal
    projected_amount: Decimal = Decimal("0")
    # actual_amount minus projected_amount; positive means the bill ran high.
    variance: Decimal = Decimal("0")
    notes: Optional[str] = None


class BillToConfirmOut(BaseModel):
    """One eligible bill inside its statement-to-due-date window, still
    unconfirmed for that occurrence. See services/bill_prompts.py."""
    recurring_item_id: int
    name: str
    estimated_amount: Decimal
    statement_date: date
    due_date: date


class AmountDriftOut(BaseModel):
    """A recurring item whose latest linked payment differs from its planned
    amount. varies=True means its recent payments swing too much to suggest
    one number. See services/amount_drift.py."""
    recurring_item_id: int
    name: str
    type: RecurringType
    planned_amount: Decimal
    latest_amount: Decimal
    latest_date: date
    recent_amounts: list[Decimal]
    varies: bool


class AmountDriftAnswer(BaseModel):
    """update: take the latest payment as the amount from now on. keep: leave
    it and stay quiet until a newer payment posts. varies: never ask again."""
    action: Literal["update", "keep", "varies"]


class RecurringLinkPattern(BaseModel):
    """Attach a detected bank descriptor to an existing recurring item."""
    pattern: str
    field: str = "description"          # description | merchant
    pattern_type: str = "contains"      # contains | startswith | regex
    backfill: bool = True

    @field_validator("pattern")
    @classmethod
    def _pattern_not_blank(cls, v: str) -> str:
        # A blank pattern would match every transaction and silently recategorize
        # the whole ledger on backfill.
        if not v or not v.strip():
            raise ValueError("pattern must not be empty")
        return v.strip()


class RecurringLinkResult(BaseModel):
    rule_id: Optional[int] = None
    rule_created: bool = False
    linked_checking: int = 0
    linked_card: int = 0
    category_name: Optional[str] = None


class RecurringSkipBody(BaseModel):
    """Body for POST/DELETE /recurring/{item_id}/skip -- the (year, month)
    a floating item's occurrence is marked 'not this month'."""
    year: int
    month: int

    @field_validator("month")
    @classmethod
    def validate_month(cls, v: int) -> int:
        # Same bounds pattern as day_of_month/statement_day above -- an
        # out-of-range month (0, 13, -5, ...) would silently create a skip
        # row that can never match any real (item, year, month) lookup.
        if not (1 <= v <= 12):
            raise ValueError("month must be between 1 and 12")
        return v


class RecurringFloatingStatus(BaseModel):
    """One row of GET /recurring/floating-status?year=&month= -- the
    Matched/Pending/Skipped read for one active floating item in one
    calendar month (Task 5 of the floating-recurring-expenses plan).

    matched_amount and variance are server-computed (variance =
    matched_amount - the item's planned amount) so the frontend never does
    money arithmetic of its own. "matched" wins over "skipped": a stale
    RecurringSkip row for the same (item, year, month) is deleted as soon
    as a linked transaction is found, so the two statuses can never both
    be true for the same month.
    """
    recurring_item_id: int
    status: Literal["matched", "pending", "skipped"]
    matched_date: Optional[date] = None
    matched_amount: Optional[Decimal] = None
    variance: Optional[Decimal] = None


class CategoryRolloverUpdate(BaseModel):
    rollover_enabled: bool


class RecurringSuggestion(BaseModel):
    description: str
    median_amount: Decimal
    frequency: RecurringFrequency
    occurrences: int
    pattern_key: str = ""


class MonthlySummary(BaseModel):
    year: int
    month: int
    top_category: Optional[str]
    top_category_amount: Optional[Decimal]
    mom_delta: Optional[Decimal]  # current - prior month total spending
    mom_delta_pct: Optional[Decimal]  # percentage change, None if prior month was zero
    net_cashflow: Decimal  # total credits - total debits
    text: str  # plain-English narrative


# ── Credit Cards ──────────────────────────────────────────────────────────────

class CreditCardCreate(BaseModel):
    name: str
    last_four: Optional[str] = None
    credit_limit: Decimal
    statement_day: int
    due_day: int
    current_balance: Decimal = Decimal("0")
    balance_due: Decimal = Decimal("0")
    next_payment_date: Optional[date] = None
    monthly_spend_estimate: Optional[Decimal] = None
    pending_charges: Decimal = Decimal("0")
    notes: Optional[str] = None


class CreditCardUpdate(BaseModel):
    name: Optional[str] = None
    last_four: Optional[str] = None
    credit_limit: Optional[Decimal] = None
    statement_day: Optional[int] = None
    due_day: Optional[int] = None
    current_balance: Optional[Decimal] = None
    balance_due: Optional[Decimal] = None
    next_payment_date: Optional[date] = None
    monthly_spend_estimate: Optional[Decimal] = None
    pending_charges: Optional[Decimal] = None
    is_active: Optional[bool] = None
    notes: Optional[str] = None


class CreditCardOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    last_four: Optional[str]
    credit_limit: Decimal
    statement_day: int
    due_day: int
    current_balance: Decimal
    balance_due: Decimal
    next_payment_date: Optional[date]
    monthly_spend_estimate: Optional[Decimal]
    pending_charges: Decimal
    is_active: bool
    notes: Optional[str]
    utilization_pct: float = 0.0
    updated_at: datetime
    payment_sent_pending_sync: bool = False
    payment_sent_amount: Optional[Decimal] = None
    pending_charges_updated_at: Optional[datetime] = None
    balance_due_updated_at: Optional[datetime] = None
    # Why balance_due looks like it was probably already paid but couldn't
    # be auto-cleared (see services/statement_reconcile.py's
    # statement_stale_reason) -- None when nothing looks off. Computed with
    # date.today() at response time, not persisted.
    statement_stale_reason: Optional[str] = None
    # Computed on the backend at response time (services/net_position.py);
    # pending_charges above is the raw hand-typed field, for the edit form only.
    pending_effective: Decimal = Decimal("0")
    spent_this_cycle: Decimal = Decimal("0")
    after_pending: Decimal = Decimal("0")


class CreditCardPaymentCreate(BaseModel):
    checking_account_id: int
    date: date
    amount: Decimal
    notes: Optional[str] = None


class CreditCardPaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    card_id: int
    checking_account_id: int
    date: date
    amount: Decimal
    notes: Optional[str]
    created_at: datetime


class CreditCardDueEntry(BaseModel):
    card_id: int
    card_name: str
    due_day: int
    next_due_date: date
    balance_due: Decimal
    current_balance: Decimal


class CardTransactionCreate(BaseModel):
    date: date
    amount: Decimal  # positive=charge, negative=refund
    merchant: str
    description: Optional[str] = None
    category_id: Optional[int] = None


class CardTransactionUpdate(BaseModel):
    category_id: Optional[int] = None
    merchant: Optional[str] = None
    description: Optional[str] = None


class CardPendingTransactionOut(BaseModel):
    """A not-yet-posted card charge from the issuer's pending feed."""
    model_config = ConfigDict(from_attributes=True)
    id: int
    card_id: int
    date: date
    amount: Decimal  # positive=charge, negative=refund
    merchant: str
    synced_at: datetime


class AccountPendingTransactionOut(BaseModel):
    """A not-yet-posted checking transaction from the bank's pending list."""
    model_config = ConfigDict(from_attributes=True)
    id: int
    account_id: int
    date: date
    amount: Decimal  # checking convention: negative=money out
    description: str
    synced_at: datetime


class AccountBalanceOut(BaseModel):
    """One account's posted balance and the balance as if its pending rows go through."""
    account_id: int
    posted: Decimal
    pending_total: Decimal  # signed sum of live pending rows (0 when not live)
    pending_count: int
    pending: list[AccountPendingTransactionOut] = []  # the live rows, newest first
    after_pending: Decimal  # posted + pending_total
    month_start_balance: Decimal  # after_pending minus this month's posted and pending flow
    month_change_pct: Decimal | None  # percent change over the month; None when the start is ~0


class RunningBalanceRow(BaseModel):
    """The balance right after one row on the Transactions page's checking list."""
    kind: Literal["pending", "posted"]
    id: int  # AccountPendingTransaction.id or Transaction.id
    date: date
    balance_after: Decimal


class AccountBalancesOut(BaseModel):
    accounts: list[AccountBalanceOut]  # every active account, in id order
    total_after_pending: Decimal  # sum of after_pending over the list


class NetPositionOut(BaseModel):
    checking_total: Decimal  # active checking accounts' posted balances
    cards_due_total: Decimal  # active cards' statement balances due
    net_position: Decimal  # checking_total - cards_due_total
    explain: Explanation


class CardTransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    card_id: int
    category_id: Optional[int]
    date: date
    amount: Decimal
    merchant: str
    description: Optional[str]
    source: str
    external_id: Optional[str] = None
    created_at: datetime


class RawSnapshotOut(BaseModel):
    external_id: str
    raw_json: str
    captured_at: datetime


class MerchantAliasCreate(BaseModel):
    pattern: str
    display_name: str


class MerchantAliasOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    pattern: str
    display_name: str


class EnvStatusEntry(BaseModel):
    """An env-only setting's name and whether it's set. Never its value."""
    key: str
    configured: bool


class AppSettingsOut(BaseModel):
    smtp_host: Optional[str] = None
    smtp_port: Optional[int] = None
    smtp_user: Optional[str] = None
    smtp_from: Optional[str] = None
    daily_summary_hour: Optional[int] = None
    weekly_digest_day: Optional[str] = None
    weekly_digest_enabled: Optional[bool] = None
    report_recipients: Optional[str] = None
    # Presence flag, not the secret -- see routers/settings.py.
    smtp_pass_set: bool = False
    encryption_configured: bool = False
    env_status: list[EnvStatusEntry] = []


class AppSettingsUpdate(BaseModel):
    """All optional: PATCH semantics, exclude_unset distinguishes "clear this"
    (explicit null/"") from "leave it alone" (absent)."""
    smtp_host: Optional[str] = None
    smtp_port: Optional[int] = None
    smtp_user: Optional[str] = None
    smtp_pass: Optional[str] = None
    smtp_from: Optional[str] = None
    daily_summary_hour: Optional[int] = None
    weekly_digest_day: Optional[str] = None
    weekly_digest_enabled: Optional[bool] = None
    report_recipients: Optional[str] = None

    @field_validator("daily_summary_hour")
    @classmethod
    def _valid_hour(cls, v):
        if v is not None and not (0 <= v <= 23):
            raise ValueError("daily_summary_hour must be between 0 and 23")
        return v

    @field_validator("weekly_digest_day")
    @classmethod
    def _valid_day(cls, v):
        if v is None or v == "":
            return v
        allowed = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
        if v.strip().lower() not in allowed:
            raise ValueError(f"weekly_digest_day must be one of {sorted(allowed)}")
        return v.strip().lower()

    @field_validator("report_recipients")
    @classmethod
    def _valid_recipients(cls, v):
        """Catch a typo'd address at save time rather than discovering it as a
        silent non-delivery a day later."""
        if not v or not v.strip():
            return v
        bad = [p.strip() for p in v.split(",") if p.strip() and "@" not in p]
        if bad:
            raise ValueError(f"Not valid email addresses: {', '.join(bad)}")
        return v


class SchedulerRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    job_name: str
    last_attempt_at: Optional[datetime] = None
    last_success_at: Optional[datetime] = None
    last_error: Optional[str] = None

    @field_serializer("last_error")
    def _redact_last_error(self, v: Optional[str]) -> Optional[str]:
        return redact_secrets(v) if v else v


# ── Spending Analysis ─────────────────────────────────────────────────────────

class SpendingSubCategory(BaseModel):
    category_id: int
    category_name: str
    color: str
    budgeted: Decimal
    actual: Decimal
    variance: Decimal
    breakdown_by_source: dict[str, Decimal]  # {"Chase Sapphire": 834.00, "Checking": 70.00}


class SpendingTopLevel(BaseModel):
    category_id: int
    category_name: str
    color: str
    budgeted: Decimal
    actual: Decimal
    variance: Decimal
    # Spending you can decide about this month, vs commitments made before it
    # started. Without the split the page headlines Mortgage and Tithe as if
    # they were choices and buries the part that is actually steerable.
    is_discretionary: bool = False
    # Spend filed on this parent itself, not on one of its children.
    direct_actual: Decimal = Decimal("0")
    children: list[SpendingSubCategory]


class SpendingOverview(BaseModel):
    start_date: date
    end_date: date
    categories: list[SpendingTopLevel]
    total_budgeted: Decimal
    total_actual: Decimal
    total_variance: Decimal
    discretionary_actual: Decimal = Decimal("0")
    discretionary_budgeted: Decimal = Decimal("0")
    fixed_actual: Decimal = Decimal("0")
    # Discretionary budget minus discretionary spend; negative means over.
    discretionary_left: Decimal = Decimal("0")
    # Spend by where it landed ("Checking", a card's name), split the way the
    # headline figures are: discretionary categories, the rest, and both.
    discretionary_by_source: dict[str, Decimal] = {}
    fixed_by_source: dict[str, Decimal] = {}
    total_by_source: dict[str, Decimal] = {}


class MonthlySpendingEntry(BaseModel):
    month: str  # "2026-04"
    total: Decimal
    checking: Decimal
    cards: Decimal
    # Mean of `total` over every month in the response (the bar chart's average
    # line); None unless the response holds more than one month.
    monthly_average: Optional[Decimal] = None


class CategoryMonthlyTotal(BaseModel):
    category_id: int
    category_name: str
    color: str
    total: Decimal
    # Mean of this category's totals over the full months in the response (the
    # current calendar month excluded); None when no full month is present.
    monthly_average: Optional[Decimal] = None


class MonthlyCategoryRow(BaseModel):
    month: str
    total: Decimal
    categories: list[CategoryMonthlyTotal]
    # Real category ids folded into the synthetic "Everything else" band this
    # month (empty when nothing collapsed); the drill-down queries these.
    collapsed_category_ids: list[int] = []


# ── Import ────────────────────────────────────────────────────────────────────

class ImportPreviewRow(BaseModel):
    row_index: int
    date: date
    description: str
    amount: Decimal
    category_id: Optional[int]
    category_name: Optional[str]
    needs_review: bool
    is_transfer: bool = False
    suggested_recurring_item_id: Optional[int] = None
    suggested_recurring_item_name: Optional[str] = None


class ImportPreviewStats(BaseModel):
    total: int
    categorized: int
    needs_review: int


class ImportPreviewResponse(BaseModel):
    format: ImportFormat
    rows: list[ImportPreviewRow]
    stats: ImportPreviewStats


class ImportConfirmRow(BaseModel):
    date: date
    description: str
    amount: Decimal
    category_id: Optional[int] = None
    notes: Optional[str] = None
    recurring_item_id: Optional[int] = None
    is_transfer: bool = False
    # Provider transaction id when the row came from a bank sync; None for
    # CSV/OFX and manual rows.
    external_id: Optional[str] = None
    purchase_date: Optional[date] = None


class ImportConfirmRequest(BaseModel):
    account_id: Optional[int] = None
    card_id: Optional[int] = None
    rows: list[ImportConfirmRow]


class ImportConfirmResponse(BaseModel):
    imported: int
    skipped_duplicates: int


# ── Bank Sync (SimpleFIN + Plaid) ────────────────────────────────────────────

class BankConnectionAccountOut(BaseModel):
    """One discovered account on the connection, for the mapping UI. `mask`
    and `kind` (Plaid's subtype, falling back to type) are Plaid-only and
    None for a SimpleFIN account."""
    simplefin_account_id: str
    name: str
    org_name: str
    balance: Decimal
    currency: str
    mask: Optional[str] = None
    kind: Optional[str] = None


class BankConnectionConnectRequest(BaseModel):
    setup_token: str


class BankConnectionConnectResponse(BaseModel):
    connection_id: int
    accounts: list[BankConnectionAccountOut]


class BankConnectionLinkRequest(BaseModel):
    simplefin_account_id: str
    simplefin_account_name: str
    local_account_id: Optional[int] = None
    local_credit_card_id: Optional[int] = None
    # When another active link (any connection, either provider) already
    # targets the same local account/card, deactivate it instead of 409ing.
    switch_existing: bool = False


class BankConnectionLinkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    simplefin_account_id: str
    simplefin_account_name: str
    local_account_id: Optional[int]
    local_credit_card_id: Optional[int]
    last_synced_at: Optional[datetime]
    is_active: bool


class BankConnectionStatusOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    provider: str
    status: BankConnectionStatus
    last_synced_at: Optional[datetime]
    last_error: Optional[str]

    @field_serializer("last_error")
    def _redact_last_error(self, v: Optional[str]) -> Optional[str]:
        return redact_secrets(v) if v else v

    links: list[BankConnectionLinkOut]
    # Read off the ORM row only to derive first_import_done; never sent.
    sync_cursor: Optional[str] = Field(default=None, exclude=True)

    @computed_field
    @property
    def first_import_done(self) -> bool:
        """A Plaid connection's first import has run once its cursor is set
        (always False for SimpleFIN, which has no cursor)."""
        return self.sync_cursor is not None

    @computed_field
    @property
    def last_success_at(self) -> Optional[datetime]:
        """When this connection last pulled data successfully: the newest
        last_synced_at among its active links. Both providers stamp a link
        only after that link's import commits, unlike the connection's own
        last_synced_at, which a failed SimpleFIN run also stamps. None when
        no active link has ever synced."""
        stamps = [link.last_synced_at for link in self.links if link.is_active and link.last_synced_at]
        return max(stamps) if stamps else None


class BankSyncNowResponse(BaseModel):
    synced_connections: int
    errors: list[str]
    imported: int
    skipped_duplicates: int


# ── Bank Sync (Plaid) ─────────────────────────────────────────────────────────

class PlaidLinkTokenRequest(BaseModel):
    """connection_id present (and owned, provider="plaid") requests an
    update-mode token for reconnecting that item; absent/None requests a
    token for a brand-new link."""
    connection_id: Optional[int] = None


class PlaidLinkTokenResponse(BaseModel):
    link_token: str


class PlaidExchangeRequest(BaseModel):
    public_token: str


class PlaidFirstImportRow(BaseModel):
    date: date
    amount: Decimal
    description: str
    outcome: str  # "imported" | "matched" | "ignored"
    target: str


class PlaidFirstImportResponse(BaseModel):
    imported: int
    matched: int
    ignored: int
    rows: list[PlaidFirstImportRow]
    # Accounts on the item with no active link: their transactions are
    # skipped for good once the first import saves the cursor.
    unlinked_accounts: list[str] = []


# ── Forecast Day Checkpoints ──────────────────────────────────────────────────

class ForecastDayCheckpointUpsert(BaseModel):
    account_id: int
    actual_balance: Decimal
    note: Optional[str] = None


class ForecastDayCheckpointOut(BaseModel):
    id: int
    account_id: int
    date: date
    actual_balance: Decimal
    note: Optional[str]
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)


# ── Admin / Audit Log ─────────────────────────────────────────────────────────

class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    timestamp: datetime
    username: Optional[str]
    method: str
    path: str
    status_code: int
    duration_ms: int
    body_summary: Optional[str]


class AuditLogPage(BaseModel):
    total: int
    items: list[AuditLogOut]


# ── Analytics ─────────────────────────────────────────────────────────────────

class AvailableToSpend(BaseModel):
    monthly_income: Decimal        # month_base income_total (SS boost, include_in_forecast filter)
    committed_expenses: Decimal    # month_base expense_total
    one_offs_net: Decimal          # one-offs out less in (funded netting applied)
    spent_this_month: Decimal      # real spending so far not in bills/one-offs, plus card pending
    available: Decimal             # income - committed - one-offs - spent
    explain: Explanation
    # Starts at `available`, ends at the snapshot's Left to Spend. None only
    # when the user has no active checking account (the snapshot needs one).
    to_left_to_spend: Optional[Explanation] = None


class YearlyTrendEntry(BaseModel):
    year: int
    months: dict[str, Decimal]


class RollingMonthEntry(BaseModel):
    month: str  # "YYYY-MM"
    total: Decimal
    checking: Decimal
    cards: Decimal


# ── Savings Goals ─────────────────────────────────────────────────────────────

class SavingsGoalCreate(BaseModel):
    name: str
    target_amount: Decimal
    target_date: Optional[date] = None
    linked_account_id: Optional[int] = None
    current_amount: Decimal = Decimal("0")
    notes: Optional[str] = None


class SavingsGoalUpdate(BaseModel):
    name: Optional[str] = None
    target_amount: Optional[Decimal] = None
    target_date: Optional[date] = None
    linked_account_id: Optional[int] = None
    current_amount: Optional[Decimal] = None
    notes: Optional[str] = None
    is_active: Optional[bool] = None


class SavingsGoalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    target_amount: Decimal
    target_date: Optional[date] = None
    linked_account_id: Optional[int] = None
    current_amount: Decimal
    notes: Optional[str] = None
    is_active: bool
    created_at: datetime
    percent_complete: float = 0.0
    monthly_needed: Optional[Decimal] = None
    months_remaining: Optional[int] = None


# ── Net Worth ─────────────────────────────────────────────────────────────────

class ManualAssetCreate(BaseModel):
    name: str
    asset_type: str
    current_value: Decimal
    as_of_date: date


class ManualAssetUpdate(BaseModel):
    name: Optional[str] = None
    asset_type: Optional[str] = None
    current_value: Optional[Decimal] = None
    as_of_date: Optional[date] = None


class ManualAssetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    asset_type: str
    current_value: Decimal
    as_of_date: date


class ManualLiabilityCreate(BaseModel):
    name: str
    liability_type: str
    current_balance: Decimal
    as_of_date: date


class ManualLiabilityUpdate(BaseModel):
    name: Optional[str] = None
    liability_type: Optional[str] = None
    current_balance: Optional[Decimal] = None
    as_of_date: Optional[date] = None


class ManualLiabilityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    liability_type: str
    current_balance: Decimal
    as_of_date: date


class NetWorthTotals(BaseModel):
    manual_assets: Decimal
    account_balances: Decimal
    total_assets: Decimal  # manual_assets + account_balances
    manual_liabilities: Decimal
    card_balances: Decimal
    total_liabilities: Decimal  # manual_liabilities + card_balances
    net_worth: Decimal  # total_assets - total_liabilities
    explain: Explanation


class NetWorthSnapshotOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    snapshot_date: date
    total_assets: Decimal
    total_liabilities: Decimal
    net_worth: Decimal


# ── Forecast Scenarios ────────────────────────────────────────────────────────

class ScenarioCreate(BaseModel):
    name: str
    notes: Optional[str] = None


class ScenarioUpdate(BaseModel):
    name: Optional[str] = None
    notes: Optional[str] = None


class ScenarioOverrideCreate(BaseModel):
    recurring_item_id: int
    amount_delta: Decimal


class ScenarioOverrideOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    recurring_item_id: int
    amount_delta: Decimal
    committed_previous_amount: Optional[Decimal] = None


class ScenarioProposedItemCreate(BaseModel):
    """Validated exactly as strictly as RecurringCreate, because committing a
    scenario copies these fields verbatim into a real RecurringItem row.

    Before this matched, `type` was a bare str and an unknown value 500'd on
    the way to the forecast, while `day_of_month` had no bounds at all: 45
    silently meant "last day of month" in the preview, and a negative day
    never fired, so committing one created a real bill that was permanently
    invisible. The form is a plain number input, so that was a typo away.
    """
    name: str
    amount: Decimal
    type: RecurringType = RecurringType.expense
    frequency: RecurringFrequency = RecurringFrequency.monthly
    day_of_month: int = 1  # 1-31; 0 = last day
    month_of_year: Optional[int] = None
    start_date: date
    end_date: Optional[date] = None
    account_id: int
    card_id: Optional[int] = None
    category_id: Optional[int] = None

    @field_validator("day_of_month")
    @classmethod
    def validate_day(cls, v: int) -> int:
        if not (0 <= v <= 31):
            raise ValueError("day_of_month must be 0 (last day) or 1-31")
        return v


class ScenarioProposedItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    amount: Decimal
    type: str
    frequency: str
    day_of_month: int
    month_of_year: Optional[int] = None
    start_date: date
    end_date: Optional[date] = None
    account_id: int
    card_id: Optional[int] = None
    category_id: Optional[int] = None
    committed_recurring_item_id: Optional[int] = None


class ScenarioProposedExpenseCreate(BaseModel):
    name: str
    amount: Decimal
    expected_date: date
    # Enum for the same reason as the item schema above: commit copies this
    # straight onto a real PlannedExpense, where an unrecognised direction
    # decides the sign of real money.
    direction: PlannedDirection = PlannedDirection.outflow
    account_id: Optional[int] = None
    card_id: Optional[int] = None
    funding_account_id: Optional[int] = None
    category_id: Optional[int] = None


class ScenarioProposedExpenseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    amount: Decimal
    expected_date: date
    direction: str
    account_id: Optional[int] = None
    card_id: Optional[int] = None
    funding_account_id: Optional[int] = None
    category_id: Optional[int] = None
    committed_planned_expense_id: Optional[int] = None


class ScenarioOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    status: str
    committed_at: Optional[datetime] = None
    notes: Optional[str] = None
    created_at: datetime
    overrides: list[ScenarioOverrideOut] = []
    proposed_items: list[ScenarioProposedItemOut] = []
    proposed_expenses: list[ScenarioProposedExpenseOut] = []


class ScenarioCommitResult(BaseModel):
    """Counts only. Both directions use the same shape so the UI has one
    success message to render; the unused keys are zero."""
    items_created: int = 0
    expenses_created: int = 0
    overrides_applied: int = 0
    items_removed: int = 0
    expenses_removed: int = 0
    overrides_restored: int = 0


class ScenarioImpactColumn(BaseModel):
    low: Decimal
    low_date: Optional[date] = None
    safety_margin_weekly: Decimal
    total_monthly_commitments: Decimal


class ScenarioImpact(BaseModel):
    baseline: ScenarioImpactColumn
    scenario: ScenarioImpactColumn


# ── Planned Expenses ─────────────────────────────────────────────────────────

class PlannedExpenseCreate(BaseModel):
    name: str
    amount: Decimal
    expected_date: date
    notes: Optional[str] = None
    category_id: Optional[int] = None
    account_id: Optional[int] = None
    card_id: Optional[int] = None
    direction: PlannedDirection = PlannedDirection.outflow
    # Funding source for a purchase paid out of savings rather than the
    # month's cash flow. Derived into a transfer by the forecast, so it can
    # never drift from the purchase date the way a separate record can.
    funding_account_id: Optional[int] = None
    funding_amount: Optional[Decimal] = None
    funding_lead_days: int = 0

    @model_validator(mode="after")
    def _outflow_amount_is_positive(self):
        if self.direction == PlannedDirection.outflow and self.amount <= 0:
            raise ValueError("amount must be greater than zero for an outflow")
        return self


class PlannedExpenseUpdate(BaseModel):
    name: Optional[str] = None
    amount: Optional[Decimal] = None
    expected_date: Optional[date] = None
    notes: Optional[str] = None
    category_id: Optional[int] = None
    account_id: Optional[int] = None
    card_id: Optional[int] = None
    direction: Optional[PlannedDirection] = None
    funding_account_id: Optional[int] = None
    funding_amount: Optional[Decimal] = None
    funding_lead_days: Optional[int] = None


class PlannedExpenseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    amount: Decimal
    expected_date: date
    notes: Optional[str]
    category_id: Optional[int]
    account_id: Optional[int]
    card_id: Optional[int] = None
    direction: PlannedDirection
    funding_account_id: Optional[int] = None
    funding_amount: Optional[Decimal] = None
    funding_lead_days: int = 0
    settled_on: Optional[date] = None
    actual_amount: Optional[Decimal] = None
    is_settled: bool = False
    installment_group_id: Optional[int] = None
    is_refund_watch: bool = False
    created_at: datetime


class InstallmentLegIn(BaseModel):
    amount: Decimal
    expected_date: date

    @model_validator(mode="after")
    def _amount_is_positive(self):
        if self.amount <= 0:
            raise ValueError("each installment's amount must be greater than zero")
        return self


class PlannedExpenseInstallmentsCreate(BaseModel):
    """A one-off split into 2-6 dated legs, all outflow, sharing one
    account/card -- see docs/superpowers/specs/2026-11-20-split-one-off-installments-design.md.
    Funding fields are deliberately absent: a split installment plan is never
    savings-funded in this flow."""
    name: str
    legs: list[InstallmentLegIn]
    notes: Optional[str] = None
    category_id: Optional[int] = None
    account_id: Optional[int] = None
    card_id: Optional[int] = None

    @model_validator(mode="after")
    def _two_to_six_legs(self):
        # 2/6 are literals, not an import, to avoid a schemas<->services
        # import cycle (installment_plan imports schemas). Keep this bound
        # in sync with installment_plan.MIN_INSTALLMENTS/MAX_INSTALLMENTS.
        if not (2 <= len(self.legs) <= 6):
            raise ValueError(
                "a split one-off needs between 2 and 6 installments "
                "-- more than 6 should be a recurring item instead",
            )
        return self


class PlannedExpenseInstallmentsOut(BaseModel):
    legs: list[PlannedExpenseOut]


class PlannedExpensePartialPaidIn(BaseModel):
    amount_paid: Decimal
    date_paid: date

    @model_validator(mode="after")
    def _amount_paid_is_positive(self):
        if self.amount_paid <= 0:
            raise ValueError("amount paid must be greater than zero")
        return self


class BeforeAfter(BaseModel):
    before: Decimal
    after: Decimal


class CardPaymentImpact(BaseModel):
    """A card-routed one-off reaches checking on the card's payoff date, as its
    own "(via card)" line. `due` is that date, from the forecast engine's own
    routing; `amount` is the draft's amount."""
    card_id: int
    due: date
    amount: Decimal


class OneOffPreviewOut(BaseModel):
    """What a draft one-off would do to the Safety Margin, without saving it."""
    safety_margin_weekly: BeforeAfter
    safety_margin: BeforeAfter
    card_payment: Optional[CardPaymentImpact] = None


class InstallmentsPreviewOut(BaseModel):
    """What a draft split one-off (2-6 legs) would do to the Safety Margin,
    without saving it -- the group analogue of OneOffPreviewOut. `card_payments`
    holds one entry per DISTINCT due date across all legs (legs due the same
    statement cycle are collapsed into one summed entry), so installments
    spanning more than one statement cycle show every cycle's impact rather
    than just the first or last."""
    safety_margin_weekly: BeforeAfter
    safety_margin: BeforeAfter
    card_payments: list[CardPaymentImpact] = []


class PlannedExpenseSettle(BaseModel):
    """Close out a one-off once its date has passed.

    `actual_amount` is optional because the two real outcomes differ: it
    happened (record what actually moved, which is rarely the estimate) or it
    didn't happen at all (settle with nothing, keeping the row as a record of
    a prediction that missed rather than deleting the evidence)."""
    actual_amount: Optional[Decimal] = None
    settled_on: Optional[date] = None


# ── Planned Transfers ────────────────────────────────────────────────────────

class PlannedTransferCreate(BaseModel):
    from_account_id: Optional[int] = None
    to_account_id: int
    amount: Decimal
    target_date: date
    suggested: bool = False
    notes: Optional[str] = None

    @field_validator("amount")
    @classmethod
    def amount_positive(cls, v: Decimal) -> Decimal:
        if v <= 0:
            raise ValueError("amount must be greater than 0")
        return v


class PlannedTransferUpdate(BaseModel):
    """`status` is deliberately absent.

    The only sanctioned status transitions are the dedicated
    /mark-scheduled endpoint and the auto-verifier. Letting a plain PATCH
    set an arbitrary status (notably verified -> pending) would silently
    re-enable forecast injection for a transfer whose real transaction is
    already in actuals, double-counting it.
    """
    from_account_id: Optional[int] = None
    to_account_id: Optional[int] = None
    amount: Optional[Decimal] = None
    target_date: Optional[date] = None
    notes: Optional[str] = None

    @field_validator("amount")
    @classmethod
    def amount_positive(cls, v: Optional[Decimal]) -> Optional[Decimal]:
        if v is not None and v <= 0:
            raise ValueError("amount must be greater than 0")
        return v


class PlannedTransferOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    from_account_id: Optional[int]
    to_account_id: int
    amount: Decimal
    target_date: date
    status: PlannedTransferStatus
    suggested: bool
    notes: Optional[str]
    verified_transaction_id: Optional[int]
    created_at: datetime


# ── Sankey ────────────────────────────────────────────────────────────────────

class SankeyNode(BaseModel):
    id: str
    name: str
    type: str  # "income" or "expense"


class SankeyLink(BaseModel):
    source: str
    target: str
    value: Decimal


class SankeyResponse(BaseModel):
    nodes: list[SankeyNode]
    links: list[SankeyLink]


# ── Tax Summary ───────────────────────────────────────────────────────────────

class TaxSummaryRow(BaseModel):
    date: date
    description: str
    amount: Decimal
    category_name: str


class TaxSummaryResponse(BaseModel):
    year: int
    rows: list[TaxSummaryRow]
    total_amount: Decimal


# ── Merchant spending ─────────────────────────────────────────────────────────

class MerchantSpendingEntry(BaseModel):
    name: str
    total: Decimal
    count: int


class SpendingLineItem(BaseModel):
    """One row behind a spending total. Deliberately spans both checking and
    card sources so the drill-down shows exactly what composes the bar --
    transfers and card payoffs are already excluded upstream."""
    date: date_type
    description: str
    amount: Decimal
    source: str  # "checking" | "card"


class DailySpendEntry(BaseModel):
    date: date_type
    total: Decimal
    count: int  # charges only; refunds net into `total`


class WeekdayStat(BaseModel):
    weekday: int  # 0=Sunday .. 6=Saturday
    name: str
    big_days: int
    share: float
    avg_spend: Decimal


class MonthPartStat(BaseModel):
    label: str
    big_days: int
    share: float
    avg_spend: Decimal = Decimal("0")


class DailyPatterns(BaseModel):
    enough_history: bool
    window_start: date_type
    window_end: date_type
    threshold: Optional[Decimal] = None
    big_day_count: int = 0
    weekdays: list[WeekdayStat] = []
    month_parts: list[MonthPartStat] = []
    top_dates_of_month: list[int] = []
    top_days: list[DailySpendEntry] = []
    no_spend_days: int = 0
    quiet_weekdays: list[int] = []


class CategoryMove(BaseModel):
    category_id: int
    category_name: str
    color: Optional[str] = None
    actual: Decimal
    average: Decimal  # prorated when the month is the current one
    delta: Decimal
    pct: float


class SpendingInsights(BaseModel):
    hot: list[CategoryMove]
    cooling: list[CategoryMove]
    new_merchants: list[MerchantSpendingEntry]
    largest: Optional[SpendingLineItem] = None


class HistoryMonth(BaseModel):
    month: str  # "YYYY-MM"
    total: Decimal


class SpendingHistory(BaseModel):
    """Twelve-month history for one category (fills `top`) or one merchant
    (fills `recent`). Context only."""
    name: str
    months: list[HistoryMonth]
    average: Optional[Decimal] = None  # full months only
    pace_average: Optional[Decimal] = None  # What changed's prorated basis; the pill reads this
    top: Optional[list[MerchantSpendingEntry]] = None
    recent: Optional[list[SpendingLineItem]] = None


class RecentActivityItem(BaseModel):
    """One row for the Dashboard's 'Recent transactions' card -- a newest-
    first merge of checking + card activity. Same transfer/card-payoff
    exclusions as the Spending page (filter_real_spend, is_card_payment) so
    this list never shows something the Spending page would call noise."""
    id: int
    uid: str  # "checking-12" / "card-7" -- stable React key across sources
    date: date_type
    description: str
    amount: Decimal  # signed: spending negative, income/refunds positive
    category_name: Optional[str] = None
    source: str  # "checking" | "card"
    source_name: str  # the account or card name


class WeeklyDigestCategory(BaseModel):
    category_id: int
    category_name: str
    total: Decimal


class CardSnapshot(BaseModel):
    id: int
    name: str
    current_balance: Decimal
    # The already-statemented total that gets paid on due_day -- the same
    # figure forecast_engine subtracts as "CC Payment: <card>". Carried here
    # so the daily email can break a blended current_balance into settled
    # debt vs. new spend without re-deriving either from the model.
    balance_due: Decimal
    pending_charges: Decimal
    credit_limit: Decimal
    utilization_pct: float
    due_day: int
    # See CreditCardOut.statement_stale_reason -- same meaning, computed the
    # same way (date.today()), surfaced here too so the daily/weekly email
    # can carry the same warning the Dashboard shows.
    statement_stale_reason: Optional[str] = None


class WeeklyLow(BaseModel):
    """Lowest projected balance in one rolling 7-day bucket of the display
    window. The display walk is unmasked: a bucket holding a locked
    statement-payment dip reports the dip, with `note`, and a low with a note
    is "ok" unless below $0 (no cushion alarm). `amount`/`date` are None when every day is masked (a gap,
    never $0); `end` is inclusive."""
    start: date_type
    end: date_type
    amount: Optional[Decimal] = None
    date: Optional[date_type] = None
    status: Literal["ok", "warning", "danger"] = "ok"
    # "after the {card} statement payment" when the low sits in a locked
    # statement-payment dip; never carries an amount.
    note: Optional[str] = None


class BudgetSnapshot(BaseModel):
    as_of: date
    leftover: Decimal
    left_to_spend: Decimal
    left_to_spend_weekly: Decimal
    # Decision support for the two thresholds. Weekly spendable below zero
    # means this month's savings transfer gets skipped; safety margin below
    # zero means money has to come back out of savings.
    savings_budget: Decimal
    left_to_spend_if_savings_skipped: Decimal
    savings_pull_needed: Decimal
    # Bonus-as-reserve: how big the gap is this month, what covering it for
    # the rest of the year would take, and whether savings can absorb that.
    shortfall_this_month: Decimal
    reserve_needed: Decimal
    savings_balance: Decimal
    months_left_in_year: int
    spendable_today: Decimal
    days_left_in_week: int
    on_pace: bool
    # Renamed from not_saving/not_saving_weekly 2026-08-13 -- "Not Saving"
    # didn't say what it measured and reads oddly once positive. This is the
    # lowest projected checking balance from today through the end of next
    # month (the 3-month low until 2026-11-06) after also reserving the
    # recurring card bills still due this month: positive means that much
    # room above zero before touching savings; negative means the plan
    # already runs into savings even before anything unexpected happens.
    safety_margin: Decimal
    safety_margin_weekly: Decimal
    # safety_margin_weekly / days_left_in_week -- the Safety Margin twin of
    # spendable_today, same quantization rule (including the last-week
    # case). Defaulted so existing callers/fixtures building a BudgetSnapshot
    # without it (e.g. test_summary_generator_next_month_low's
    # _blank_snapshot) keep working unchanged.
    safety_margin_today: Decimal = Decimal("0")
    # Safety Margin's window ends at the payoff of the card statement being
    # spent into (owner, 2026-11-30). safety_margin_per_day spreads the full
    # Safety Margin over the days until that statement closes (inclusive of
    # today); with no qualifying card the cycle fields are None and the per-day
    # figure equals safety_margin_today.
    safety_cycle_card: Optional[str] = None
    safety_cycle_close_date: Optional[date] = None
    safety_cycle_days: Optional[int] = None
    safety_margin_per_day: Decimal = Decimal("0")
    # How many active cards carry fresh pending charges, and their combined
    # total (pending.card_pending, non-zero cards only). Defaulted so existing
    # callers/fixtures building a BudgetSnapshot without them keep working.
    pending_cards_count: int = 0
    pending_cards_total: Decimal = Decimal("0")
    days_remaining_in_month: int
    # The quarter's projected low point and the day it lands, read off the
    # same walk the Forecast tab draws (this month's not-yet-charged card
    # bills included). safety_margin reads a separate walk that leaves those
    # out and subtracts them itself. Surfaced because it is what the user checks before
    # approving a large purchase ('2026 Overview'!B23:C27 keeps the pair side
    # by side).
    lookahead_minimum: Decimal = Decimal("0")
    lookahead_minimum_date: Optional[date] = None
    lookahead_minimum_note: Optional[str] = None
    # Per-week lows over the same display window as lookahead_minimum, so the
    # lowest bar equals that figure. Drives the Dashboard chart.
    weekly_lows: list[WeeklyLow] = []
    # The 3-month low as a warning signal (approved 2026-11-06): "danger"
    # strictly below $0, "warning" strictly below safety_cushion, else "ok"
    # (exactly at the cushion is ok). safety_cushion is the user's setting,
    # or $1,000.00 when unset. Defaulted so existing callers/fixtures that
    # build a BudgetSnapshot without them keep working.
    lookahead_status: str = "ok"
    safety_cushion: Decimal = DEFAULT_CUSHION
    # The same floor, restricted to the calendar month after `as_of` -- the
    # daily email's "Lowest next month" line, read off the same forecast
    # walk as lookahead_minimum (see budget_snapshot._next_month_minimum).
    # API-additive: defaulted so existing callers/fixtures that construct a
    # BudgetSnapshot without these keep working unchanged.
    next_month_minimum: Decimal = Decimal("0")
    next_month_minimum_date: Optional[date] = None
    next_month_minimum_note: Optional[str] = None
    next_month_label: Optional[str] = None
    # Rounded UP to the next whole $1,000 -- how the daily email's "Move $Y
    # into checking by <date>" line is sized (see
    # services/budget_snapshot._round_up_to_thousand). 0.00 when next month's
    # low isn't negative. API-additive: defaulted so existing callers/fixtures
    # keep working unchanged.
    move_to_checking_needed: Decimal = Decimal("0.00")
    # Receipts for the headline numbers, keyed as in services/budget_snapshot.py.
    explain: dict[str, Explanation] = {}
    cards: list[CardSnapshot]
    categories: list[WeeklyDigestCategory]
    top_merchants: list[MerchantSpendingEntry]


class MonthlyDigest(BaseModel):
    """Month-to-date spending (the 1st through today); same breakdown as the weekly digest."""
    month_start: date
    month_end: date
    total_spent: Decimal
    categories: list[WeeklyDigestCategory]
    top_merchants: list[MerchantSpendingEntry]


class WeeklyDigest(BaseModel):
    week_start: date
    week_end: date
    total_spent: Decimal
    categories: list[WeeklyDigestCategory]
    top_merchants: list[MerchantSpendingEntry]
    risk: ForecastRisk
    snapshot: BudgetSnapshot


# ── Reconciliation ────────────────────────────────────────────────────────────

class ReconcileMatchedItem(BaseModel):
    transaction_id: int
    date: date
    description: str
    actual_amount: Decimal
    recurring_item_id: Optional[int] = None
    card_id: Optional[int] = None
    recurring_name: str
    expected_amount: Decimal
    variance: Decimal


class ReconcileUnmatchedRecurring(BaseModel):
    recurring_item_id: int
    name: str
    expected_amount: Decimal
    expected_day: int


class ReconcileUnmatchedTransaction(BaseModel):
    transaction_id: int
    date: date
    description: str
    amount: Decimal


class ReconcileResponse(BaseModel):
    account_id: int
    year: int
    month: int
    matched: list[ReconcileMatchedItem]
    unmatched_recurring: list[ReconcileUnmatchedRecurring]
    unmatched_transactions: list[ReconcileUnmatchedTransaction]


class MonthlyForecastSummary(BaseModel):
    account_id: int
    year: int
    month: int
    forecasted_open: Decimal
    forecasted_close: Decimal
    snapshot_taken_at: Optional[datetime]
    actual_close: Optional[Decimal]
    delta: Optional[Decimal]
    reconcile: ReconcileResponse



# ── Verification Flags ────────────────────────────────────────────────────────

class VerificationFlagCreate(BaseModel):
    feature: VerificationFeature
    reference_type: Optional[str] = None
    reference_id: Optional[int] = None
    observed: dict
    expected_value: Optional[Decimal] = None
    note: Optional[str] = None


class VerificationFlagOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    feature: VerificationFeature
    reference_type: Optional[str]
    reference_id: Optional[int]
    observed_json: str
    expected_value: Optional[Decimal]
    note: Optional[str]
    status: VerificationFlagStatus
    created_at: datetime
    resolved_at: Optional[datetime]


class VerificationFlagResolve(BaseModel):
    status: VerificationFlagStatus


# ── Transaction Rules ─────────────────────────────────────────────────────────

class TransactionRuleCreate(BaseModel):
    name: str
    field: RuleField
    pattern_type: RulePatternType
    pattern: str
    action: RuleAction
    category_id: Optional[int] = None
    priority: int = 0


class TransactionRuleUpdate(BaseModel):
    name: Optional[str] = None
    field: Optional[RuleField] = None
    pattern_type: Optional[RulePatternType] = None
    pattern: Optional[str] = None
    action: Optional[RuleAction] = None
    category_id: Optional[int] = None
    priority: Optional[int] = None
    is_active: Optional[bool] = None


class TransactionRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    field: RuleField
    pattern_type: RulePatternType
    pattern: str
    action: RuleAction
    category_id: Optional[int]
    priority: int
    is_active: bool
    created_at: datetime


class RuleTestRequest(BaseModel):
    pattern: str
    pattern_type: RulePatternType
    description: str


class RuleTestResponse(BaseModel):
    matched: bool


# ── Budget plan (Set Budgets) ─────────────────────────────────────────────────

class PlanItem(BaseModel):
    """One recurring item or planned one-off behind a Committed amount."""
    name: str
    amount: Decimal                    # this month's total for the item
    times: int = 1                     # occurrences this month (weekly bills fire 4-5x)
    recurring_item_id: Optional[int] = None
    planned_expense_id: Optional[int] = None


class PlanRow(BaseModel):
    category_id: Optional[int] = None
    category_name: str
    committed: Decimal                 # from Recurring, never typed
    flexible: Decimal                  # the stored allocation for the month
    budget: Decimal                    # committed + flexible
    is_set: bool                       # an allocation governs this month
    is_assignable: bool = False        # month-only save when carry-forward is off
    editable: bool = True              # False for a parent's own-bills row and the no-category rows
    items: list[PlanItem] = []


class PlanGroup(BaseModel):
    group_id: Optional[int] = None     # the parent category; None for Other / no category
    group_name: str
    kind: Literal["parent", "other", "uncategorized"]
    rows: list[PlanRow]
    committed: Decimal
    flexible: Decimal                  # budget - committed
    budget: Decimal
    # A budget line stored on the parent itself. It is the GROUP total: the
    # rows' committed and flexible count inside it, never on top of it.
    parent_line: Optional[Decimal] = None
    rest: Decimal = Decimal("0")       # parent_line not yet spoken for by the rows
    parent_line_short: Decimal = Decimal("0")  # rows exceed parent_line by this much


class PlanTrackLine(BaseModel):
    """One Track Budgets line. Their budgets sum to category_budget_total."""
    category_id: int
    category_name: str
    is_group: bool                     # a parent line: actuals include its children
    committed: Decimal
    flexible: Decimal
    budget: Decimal
    actual_total: Decimal
    rollover_enabled: bool = False
    rollover_balance: Decimal = Decimal("0")
    available: Decimal = Decimal("0")  # budget + rollover (when enabled): what the line may spend
    left: Decimal = Decimal("0")       # available - actual_total


class TrackTotals(BaseModel):
    """Track Budgets' headline over `BudgetPlanOut.lines`, cents-exact."""
    budgeted: Decimal
    available: Decimal
    spent: Decimal
    left: Decimal
    pct: Decimal                       # spent / available * 100; 0 when nothing is available
    over_count: int                    # lines whose spend exceeds what they have available


class BudgetPlanOut(BaseModel):
    year: int
    month: int
    income_total: Decimal              # Recurring's income + one-off inflows
    committed_total: Decimal           # Recurring's expenses + one-off outflows
    flexible_total: Decimal
    budget_total: Decimal              # committed_total + flexible_total
    left_to_assign: Decimal            # income - committed - flexible
    recurring_left_over: Decimal       # /recurring/month-summary left_over_before_budgets; = income - committed
    category_budget_total: Decimal     # what Track Budgets measures (excludes "Not in a category")
    unclassified_count: int            # recurring items with no usable category
    carry_forward: bool
    groups: list[PlanGroup]
    lines: list[PlanTrackLine]
    track_totals: TrackTotals
    # The Committed / Flexible footer of the groups the page lists (every group
    # but "Not in a category"); the full totals above include that one.
    committed_visible_total: Decimal = Decimal("0")
    flexible_visible_total: Decimal = Decimal("0")
    explain_left_to_assign: Optional[Explanation] = None


# ── Recurring Triage ──────────────────────────────────────────────────────────

class TriageItem(BaseModel):
    recurring_item_id: int
    name: str
    amount: Decimal
    frequency: RecurringFrequency
    monthly_amount: Decimal
    card_id: Optional[int] = None
    guess_category_id: Optional[int] = None
    guess_category_name: Optional[str] = None


class TriageSuggestion(BaseModel):
    pattern_key: str
    description: str
    median_amount: Decimal
    frequency: RecurringFrequency
    occurrences: int
    guess_category_id: Optional[int] = None
    guess_category_name: Optional[str] = None


class TriageDuplicate(BaseModel):
    pair_key: str
    a: TriageItem
    b: TriageItem


class TriageOut(BaseModel):
    uncategorized: list[TriageItem]
    untracked: list[TriageSuggestion]
    duplicates: list[TriageDuplicate]
    unclassified_count: int
    unclassified_monthly_total: Decimal


class TriageClassify(BaseModel):
    category_id: int
    recurring_item_id: Optional[int] = None
    pattern_key: Optional[str] = None

    @model_validator(mode="after")
    def _exactly_one_target(self):
        if (self.recurring_item_id is None) == (self.pattern_key is None):
            raise ValueError("provide exactly one of recurring_item_id or pattern_key")
        return self


class TriageClassifyResult(BaseModel):
    recurring_item_id: int
    category_id: int
    rule_id: Optional[int] = None
    rule_created: bool = False
    backfilled: int = 0


class TriageDismiss(BaseModel):
    pattern_key: str


class TriageDuplicateAction(BaseModel):
    keep_id: int
    deactivate_id: int


class TriageDuplicateResult(BaseModel):
    deactivated_id: int
    relinked: int


class ForecastBaselinePoint(BaseModel):
    date: date
    projected_balance: Decimal


class ForecastBaselineOut(BaseModel):
    year: int
    month: int
    taken_on: date
    points: list[ForecastBaselinePoint]


class BalanceFlowOut(BaseModel):
    """The Dashboard Balance Flow card's two headline figures. Both are None
    when the month has no forecast entries yet."""
    # Last balance through today minus the month's first balance.
    month_to_date_change: Optional[Decimal] = None
    # Last balance through today minus the saved start-of-month forecast for
    # today's day; None without a saved baseline.
    drift_from_forecast: Optional[Decimal] = None


# ── Adventures ───────────────────────────────────────────────────────────────

class WalletRow(BaseModel):
    id: int
    name: str
    kind: str
    balance: int
    reserved: int
    available: int
    balance_updated_at: datetime | None
    age_days: int | None
    is_active: bool
    sort_order: int


class ProgramCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    kind: models.LoyaltyKind


class ProgramUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    balance: int | None = Field(default=None, ge=0)
    is_active: bool | None = None
    sort_order: int | None = None


class PartnerIn(BaseModel):
    from_program_id: int
    to_program_id: int
    ratio: Decimal = Field(default=Decimal("1"), gt=0)
    bonus_pct: Decimal | None = Field(default=None, ge=0)
    bonus_ends_on: date | None = None


class PartnerUpdate(BaseModel):
    ratio: Decimal | None = Field(default=None, gt=0)
    bonus_pct: Decimal | None = Field(default=None, ge=0)
    bonus_ends_on: date | None = None


class PartnerOut(BaseModel):
    id: int
    from_program_id: int
    from_program_name: str
    to_program_id: int
    to_program_name: str
    ratio: Decimal
    bonus_pct: Decimal | None
    bonus_ends_on: date | None
    bonus_active: bool


class TemplateItemIn(BaseModel):
    category: models.TripCategory
    name: str = Field(min_length=1, max_length=128)
    pricing: models.TripPricing = models.TripPricing.flat
    unit_cash: Decimal | None = Field(default=None, ge=0)


class TemplateItemOut(TemplateItemIn):
    id: int
    sort_order: int
    model_config = ConfigDict(from_attributes=True)


class TripCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    destination: str | None = Field(default=None, max_length=128)
    start_date: date
    end_date: date
    travelers: int = Field(default=1, ge=1, le=20)
    default_card_id: int | None = None


class TripUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    destination: str | None = Field(default=None, max_length=128)
    start_date: date | None = None
    end_date: date | None = None
    travelers: int | None = Field(default=None, ge=1, le=20)
    default_card_id: int | None = None
    notes: str | None = None


class TripItemIn(BaseModel):
    category: models.TripCategory | None = None
    name: str | None = Field(default=None, min_length=1, max_length=128)
    pricing: models.TripPricing | None = None
    unit_cash: Decimal | None = Field(default=None, ge=0)
    payment: models.TripPayment | None = None
    points_program_id: int | None = None
    points_price: int | None = Field(default=None, ge=0)
    cash_copay: Decimal | None = Field(default=None, ge=0)
    mix_cash: Decimal | None = Field(default=None, ge=0)
    charge_date: date | None = None
    card_id: int | None = None
    transfer_from_program_id: int | None = None
    transfer_points: int | None = Field(default=None, ge=0)
    is_paid: bool | None = None


class TransferSuggestion(BaseModel):
    from_program_id: int
    from_program_name: str
    source_points: int
    partner_points: int
    bonus_pct: Decimal | None


class TripItemOut(BaseModel):
    id: int
    category: models.TripCategory
    name: str
    pricing: models.TripPricing
    unit_cash: Decimal | None
    payment: models.TripPayment
    points_program_id: int | None
    points_price: int | None
    cash_copay: Decimal
    mix_cash: Decimal | None
    charge_date: date | None
    card_id: int | None
    transfer_from_program_id: int | None
    transfer_points: int | None
    is_paid: bool
    planned_expense_id: int | None
    sort_order: int
    multiplier: int
    is_auto_buffer: bool
    cash_price: Decimal
    cash_owed: Decimal
    points_used: int
    value_cpp: Decimal | None
    suggestion: TransferSuggestion | None


class PointsSummaryRow(BaseModel):
    program_id: int
    name: str
    needed: int
    available: int
    incoming: int
    shortfall: int


class TripSummary(BaseModel):
    id: int
    name: str
    destination: str | None
    start_date: date
    end_date: date
    travelers: int
    status: models.TripStatus
    cash_total: Decimal
    cash_remaining: Decimal
    points_by_program: dict[int, int]
    fund_goal_id: int | None
    fund_current: Decimal | None
    fund_target: Decimal | None


class TripDetail(TripSummary):
    default_card_id: int | None
    notes: str | None
    items: list[TripItemOut]
    points_summary: list[PointsSummaryRow]


class FinishRequest(BaseModel):
    points_used_by_program: dict[int, int] | None = None
    force: bool = False

    @field_validator("points_used_by_program")
    @classmethod
    def _no_negative_confirmed_points(cls, v):
        if v is not None and any(amount < 0 for amount in v.values()):
            raise ValueError("points_used_by_program values must be >= 0")
        return v


# ── Wish List ──────────────────────────────────────────────────────────────

class WishItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    price: Decimal = Field(default=Decimal("0"), ge=0)
    trade_in_value: Decimal = Field(default=Decimal("0"), ge=0)
    trade_in_on: date | None = None
    target_date: date | None = None


class WishItemUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    price: Decimal | None = Field(default=None, ge=0)
    trade_in_value: Decimal | None = Field(default=None, ge=0)
    trade_in_on: date | None = None
    target_date: date | None = None
    plan_option_id: int | None = None


class WishItemRowOut(BaseModel):
    id: int
    scenario_id: int
    name: str
    rank: int
    status: str
    price: Decimal
    trade_in_value: Decimal
    trade_in_on: date | None
    target_date: date | None
    plan_option_id: int | None


class WishOptionIn(BaseModel):
    label: str = Field(min_length=1, max_length=64)
    method: models.WishMethod
    card_id: int | None = None
    months: int | None = Field(default=None, ge=1, le=84)
    apr: Decimal | None = Field(default=None, ge=0)
    down_payment: Decimal = Field(default=Decimal("0"), ge=0)


class WishOptionUpdate(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=64)
    method: models.WishMethod | None = None
    card_id: int | None = None
    months: int | None = Field(default=None, ge=1, le=84)
    apr: Decimal | None = Field(default=None, ge=0)
    down_payment: Decimal | None = Field(default=None, ge=0)


class WishOptionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    wish_item_id: int
    label: str
    method: models.WishMethod
    card_id: int | None
    months: int | None
    apr: Decimal | None
    down_payment: Decimal
    sort_order: int


class ReorderIn(BaseModel):
    ids: list[int]


class CushionIn(BaseModel):
    cushion: Decimal | None = Field(default=None, ge=0)


class CushionOut(BaseModel):
    cushion: Decimal


class WishCommitOut(BaseModel):
    placement_date: date
    option_id: int | None


class WishPlanOptionOut(BaseModel):
    option_id: int | None
    label: str
    method: str | None
    monthly_payment: Decimal | None
    total_cost: Decimal | None
    error: str | None
    safe_date: date | None
    low: Decimal | None
    low_date: date | None
    best_date: date | None
    best_low: Decimal | None
    shortfall: Decimal | None


class WishPlanItemOut(BaseModel):
    id: int
    scenario_id: int
    name: str
    rank: int
    status: str
    price: Decimal
    trade_in_value: Decimal
    trade_in_on: date | None
    target_date: date | None
    target_ignored: bool
    target_low: Decimal | None
    target_shortfall: Decimal | None
    plan_option_id: int | None
    placement_date: date | None
    fits: bool
    options: list[WishPlanOptionOut]
    explain: Explanation | None


class WishPlanOut(BaseModel):
    cushion: Decimal
    items: list[WishPlanItemOut]


# ── Bonus Plans ───────────────────────────────────────────────────────────────

class BonusPlanYearIn(BaseModel):
    year: int = Field(ge=2000, le=2100)
    gross_amount: Decimal = Field(gt=0)


class BonusPlanIn(BaseModel):
    recurring_item_id: int
    target_pct: Decimal = Field(ge=0, le=100)
    salary_lag_years: int = Field(ge=0, le=5)
    withholding_pct: Decimal = Field(ge=0, le=90)
    years: list[BonusPlanYearIn] = []

    @field_validator("years")
    @classmethod
    def unique_years(cls, v: list[BonusPlanYearIn]) -> list[BonusPlanYearIn]:
        if len({y.year for y in v}) != len(v):
            raise ValueError("each year may appear once")
        return v


class BonusPayoutOut(BaseModel):
    year: int
    date: date
    gross: Optional[Decimal]
    net: Optional[Decimal]


class BonusPlanOut(BaseModel):
    id: int
    recurring_item_id: int
    item_name: str
    target_pct: Decimal
    salary_lag_years: int
    withholding_pct: Decimal
    years: list[BonusPlanYearIn]
    upcoming: list[BonusPayoutOut]


# ── Bonus allocation (services/bonus_allocation.py) ──────────────────────────

class BonusAllocationStepIn(BaseModel):
    account_id: int
    kind: str  # "fixed" | "percent" | "rest" | "keep"
    value: Optional[Decimal] = None
    round_to: Optional[Decimal] = None

    @field_validator("kind")
    @classmethod
    def kind_valid(cls, v: str) -> str:
        if v not in ("fixed", "percent", "rest", "keep"):
            raise ValueError("kind must be one of fixed, percent, rest, keep")
        return v

    @field_validator("round_to")
    @classmethod
    def round_to_positive(cls, v: Optional[Decimal]) -> Optional[Decimal]:
        if v is not None and v <= 0:
            raise ValueError("round_to must be greater than 0 when set")
        return v

    @model_validator(mode="after")
    def _value_matches_kind(self):
        if self.kind == "fixed":
            if self.value is None or self.value <= 0:
                raise ValueError("a fixed step needs a value greater than 0")
        elif self.kind == "percent":
            if self.value is None or not (Decimal("0") < self.value <= Decimal("100")):
                raise ValueError("a percent step needs a value between 0 and 100")
        elif self.kind == "keep":
            # value is an optional extra dollar floor on top of the cushion;
            # round_to is the round-UP increment.
            if self.value is not None and self.value < 0:
                raise ValueError("a keep step's extra floor can't be negative")
        elif self.value is not None:  # rest
            raise ValueError("a rest step must have a null value")
        return self


class BonusAllocationIn(BaseModel):
    steps: list[BonusAllocationStepIn] = []
    shortfall_account_id: Optional[int] = None
    shortfall_round_to: Optional[Decimal] = None

    @field_validator("shortfall_round_to")
    @classmethod
    def shortfall_round_to_positive(cls, v: Optional[Decimal]) -> Optional[Decimal]:
        if v is not None and v <= 0:
            raise ValueError("shortfall_round_to must be greater than 0 when set")
        return v

    @field_validator("steps")
    @classmethod
    def at_most_one_rest_and_last(cls, v: list[BonusAllocationStepIn]) -> list[BonusAllocationStepIn]:
        rest_positions = [i for i, s in enumerate(v) if s.kind == "rest"]
        if len(rest_positions) > 1:
            raise ValueError("at most one rest step is allowed")
        if rest_positions and rest_positions[0] != len(v) - 1:
            raise ValueError("a rest step must be the last step")
        if sum(1 for s in v if s.kind == "keep") > 1:
            raise ValueError("at most one keep step is allowed")
        return v


class BonusAllocationOut(BaseModel):
    steps: list[BonusAllocationStepIn]
    shortfall_account_id: Optional[int]
    shortfall_round_to: Optional[Decimal]


class BonusPreviewLeg(BaseModel):
    account_id: int
    amount: Decimal


class BonusPreviewKeep(BaseModel):
    account_id: int
    amount: Decimal  # what the keep step adds to checking beyond the no-keep split
    need: Decimal  # what the low asked for, before the bonus capped it
    reason: Literal["not_needed", "covered", "partial", "shortfall_rule"]
    leftover: Decimal  # what stays in checking anyway (stays minus amount)
    still_needed: Decimal  # what the low still lacks after the kept amount: max(need - amount, 0)
    low_amount: Optional[Decimal] = None  # the forecast low it covers
    low_date: Optional[date_type] = None


class BonusPreviewOut(BaseModel):
    """The next bonus payout split as the forecast will split it."""
    date: date_type
    total: Decimal
    legs: list[BonusPreviewLeg]
    keep: Optional[BonusPreviewKeep] = None
    stays: Decimal  # everything left in the source account, keep included


# ── Change history ────────────────────────────────────────────────────────────

class HistoryCauseItem(BaseModel):
    name: str
    amount: Optional[Decimal] = None  # None for a cause inherited from a parent figure


class HistoryCause(BaseModel):
    text: str
    amount: Optional[Decimal] = None
    head: Optional[str] = None
    items: list[HistoryCauseItem] = []


class MetricChangeOut(BaseModel):
    taken_at: datetime
    previous_taken_at: datetime
    trigger: str
    old_value: Decimal
    new_value: Decimal
    delta: Decimal
    summary: str
    headline: str
    causes: list[HistoryCause]
    calc_changed: bool


class MetricHistoryOut(BaseModel):
    metric_key: str
    label: str
    current_value: Decimal
    changes: list[MetricChangeOut]


class HistoryMathPart(BaseModel):
    label: str
    delta: Decimal


class HistoryMathLine(BaseModel):
    label: str
    old: Optional[Decimal]  # None = the line was not on the earlier receipt
    new: Optional[Decimal]  # None = the line is gone from the later receipt
    parts: list[HistoryMathPart] = []


class HistoryStatementRow(BaseModel):
    taken_at: datetime
    delta: Decimal
    old_value: Decimal
    new_value: Decimal
    headline: str
    events: list[HistoryCause]
    math: list[HistoryMathLine]


class HistoryStatementDay(BaseModel):
    day: date
    delta: Decimal
    rows: list[HistoryStatementRow]


class HistoryStatementOut(BaseModel):
    metric_key: str
    label: str
    current_value: Decimal
    current_taken_at: datetime
    period_delta: Optional[Decimal]
    period_from: Optional[Decimal]
    period_since: Optional[datetime]
    days: list[HistoryStatementDay]
    has_more: bool


# ── Amazon order history ─────────────────────────────────────────────────────

class AmazonItemIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=32)
    line_no: int = Field(ge=0, le=100000)
    order_date: date
    ship_date: Optional[date] = None
    asin: Optional[str] = Field(default=None, max_length=16)
    product_name: str = Field(max_length=512)
    quantity: int = Field(ge=0, le=100000)
    item_total: Decimal = Field(ge=Decimal("-1000000000"), le=Decimal("1000000000"))
    payment_last4: Optional[str] = Field(default=None, max_length=4)
    department: Optional[str] = Field(default=None, max_length=64)
    # None = the client doesn't know (older client): never overwrites a stored flag.
    shipped_elsewhere: Optional[bool] = None


class AmazonRefundIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=32)
    # Position among all of the order's refund rows in the export, as the
    # preview returned it; the dedupe key with order_id.
    line_no: int = Field(ge=0, le=100000)
    asin: Optional[str] = Field(default=None, max_length=16)
    amount: Decimal = Field(ge=Decimal("-1000000000"), le=Decimal("1000000000"))
    refund_date: date


class AmazonPreviewStats(BaseModel):
    orders: int
    items: int
    refunds: int
    new_items: int
    existing_items: int
    first_date: Optional[date] = None
    last_date: Optional[date] = None
    total: Decimal
    skipped: int = 0  # rows dropped as unreadable or from another storefront
    too_old: int = 0  # items and refunds older than the retention window, dropped


class AmazonPreviewOut(BaseModel):
    file_kind: str
    items: list[AmazonItemIn]
    refunds: list[AmazonRefundIn]
    stats: AmazonPreviewStats


class AmazonConfirmIn(BaseModel):
    member_id: int
    since: Optional[date] = None
    file_kind: Literal["zip", "csv"] = "csv"
    items: list[AmazonItemIn] = Field(max_length=200000)
    refunds: list[AmazonRefundIn] = Field(default_factory=list, max_length=200000)


class AmazonImportOut(BaseModel):
    id: int
    member_id: int
    member_name: str
    imported_at: datetime
    rows_added: int
    rows_updated: int
    rows_skipped: int
    matched_shipments: int
    unmatched_shipments: int


class AmazonImportReassign(BaseModel):
    member_id: int


class AmazonItemTypeIn(BaseModel):
    category_id: Optional[int] = None
    remember: bool = True


class AmazonItemTypeOut(BaseModel):
    changed: int


class AmazonRuleIn(BaseModel):
    keyword: str = Field(max_length=64)
    category_id: int

    @field_validator("keyword")
    @classmethod
    def _clean_keyword(cls, v: str) -> str:
        v = v.strip().lower()
        if not v:
            raise ValueError("keyword can't be empty")
        return v


class AmazonRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    keyword: str
    category_id: int


class AmazonUntypedCountOut(BaseModel):
    count: int


class AmazonRulePreviewOut(BaseModel):
    untyped_matches: int
    typed_matches: int


class AmazonRuleApplyOut(BaseModel):
    matched: int
    changed: int


class AmazonLastImportOut(BaseModel):
    order_date: Optional[date] = None


class AmazonMemberMonth(BaseModel):
    member_id: int
    name: str
    total: Decimal


class AmazonTypeMonth(BaseModel):
    category_id: Optional[int] = None
    name: str
    color: Optional[str] = None
    total: Decimal


class AmazonSummaryMonth(BaseModel):
    month: str
    total: Decimal  # net of refunds
    refunds: Decimal  # positive amount refunded in this month
    by_member: list[AmazonMemberMonth]
    by_type: list[AmazonTypeMonth]
    # Net spend (refunds subtracted) on items typed "Wants" or anything under it.
    wants_total: Decimal = Decimal(0)


class AmazonSummaryMember(BaseModel):
    member_id: int
    name: str
    total: Decimal
    # Mean over the full (non-current) months in the range; None if there are none.
    monthly_average: Optional[Decimal] = None
    last_import_date: Optional[date] = None


class AmazonUnmatchedCharge(BaseModel):
    kind: Literal["card", "checking"]
    id: int
    date: date
    amount: Decimal
    description: str


class AmazonCoverage(BaseModel):
    amazon_charges_total: Decimal
    explained_total: Decimal
    percent: Decimal
    unmatched: list[AmazonUnmatchedCharge]


class AmazonSummaryOut(BaseModel):
    months: list[AmazonSummaryMonth]
    members: list[AmazonSummaryMember]
    coverage: AmazonCoverage
    # What skipping Wants would have saved: range total, and the mean over full months (None if none).
    # None when the user has no top-level "Wants" category.
    wants_total: Optional[Decimal] = None
    wants_monthly_average: Optional[Decimal] = None


class AmazonItemOut(BaseModel):
    id: int
    member_name: str
    order_date: date
    charge_date: Optional[date] = None
    product_name: str
    quantity: int
    item_total: Decimal
    category_id: Optional[int] = None
    category_name: Optional[str] = None
    asin: Optional[str] = None
    department: Optional[str] = None
    shipped_elsewhere: bool = False
