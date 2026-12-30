from __future__ import annotations
import calendar
from datetime import datetime, date
from decimal import Decimal
from enum import Enum as PyEnum
from sqlalchemy import (
    Boolean, Date, DateTime, Enum, ForeignKey, Index, Integer,
    Numeric, String, Text, UniqueConstraint, func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from backend.database import Base


class AccountType(str, PyEnum):
    checking = "checking"
    savings = "savings"
    money_market = "money_market"


class CategoryType(str, PyEnum):
    income = "income"
    expense = "expense"
    savings = "savings"


class RecurringType(str, PyEnum):
    income = "income"
    expense = "expense"
    credit_card_payment = "credit_card_payment"


class TransactionSource(str, PyEnum):
    manual = "manual"
    csv_import = "csv_import"
    forecast_generated = "forecast_generated"
    bank_sync = "bank_sync"


class CardTransactionSource(str, PyEnum):
    manual = "manual"
    csv_import = "csv_import"
    bank_sync = "bank_sync"


class ImportFormat(str, PyEnum):
    chase = "chase"
    amex = "amex"
    apple = "apple"
    generic = "generic"
    ofx = "ofx"


class UserRole(str, PyEnum):
    admin = "admin"
    viewer = "viewer"


class RecurringFrequency(str, PyEnum):
    monthly = "monthly"
    quarterly = "quarterly"
    yearly = "yearly"
    weekly = "weekly"
    biweekly = "biweekly"


# Seasonal recurring bills: RecurringItem.active_months is stored as a compact
# comma-separated string of month numbers ("4,5,6,7,8,9,10,11"); NULL means
# every month. A string (not a 12-bit int) so the live DB stays readable.
def parse_active_months(raw) -> frozenset[int] | None:
    """The set of active month numbers, or None when the item runs all year."""
    if not raw or not isinstance(raw, str):
        return None
    return frozenset(int(m) for m in raw.split(",") if m.strip())


def encode_active_months(months) -> str | None:
    """Sorted, deduped months -> the stored string; None or all 12 -> NULL."""
    if months is None:
        return None
    unique = sorted(set(int(m) for m in months))
    if len(unique) == 12:
        return None
    return ",".join(str(m) for m in unique)


def active_in_month(item, month: int) -> bool:
    """Does the item run in calendar month `month` (1-12)? Works on a
    RecurringItem or any stand-in object; one with no active_months runs always."""
    raw = getattr(item, "active_months", None)
    if not raw or not isinstance(raw, str):
        return True
    return str(month) in raw.split(",")


def season_conflict(frequency, month_of_year, months) -> str | None:
    """A message when a yearly/quarterly item's fire months are not all inside
    its season (`months`: iterable of ints, or None for year-round), else None.
    Such an item would silently skip those firings."""
    if not months or month_of_year is None:
        return None
    allowed = set(months)
    if frequency == RecurringFrequency.yearly:
        fires = [month_of_year]
    elif frequency == RecurringFrequency.quarterly:
        fires = [((month_of_year - 1 + 3 * k) % 12) + 1 for k in range(4)]
    else:
        return None
    outside = sorted(m for m in fires if m not in allowed)
    if not outside:
        return None
    names = ", ".join(calendar.month_abbr[m] for m in outside)
    return (f"active_months must include every month this {frequency.value} item fires "
            f"(missing: {names})")


class VerificationFeature(str, PyEnum):
    forecast = "forecast"
    transactions = "transactions"
    household_snapshot = "household_snapshot"


class VerificationFlagStatus(str, PyEnum):
    open = "open"
    resolved = "resolved"


class RuleField(str, PyEnum):
    description = "description"
    merchant = "merchant"


class RulePatternType(str, PyEnum):
    contains = "contains"
    startswith = "startswith"
    regex = "regex"


class RuleAction(str, PyEnum):
    set_category = "set_category"
    mark_transfer = "mark_transfer"


# ── Users ────────────────────────────────────────────────────────────────────

class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    hashed_password: Mapped[str] = mapped_column(String(256), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[UserRole] = mapped_column(Enum(UserRole), default=UserRole.admin, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    ss_gross_per_paycheck: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    ss_wage_base: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    ss_bonus_ytd: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    # Direct checkpoint from a real pay stub -- the dollar amount of employee-
    # side 6.2% Social Security tax withheld year-to-date, and the date of the
    # last paycheck it reflects. Preferred over reconstructing YTD gross wages
    # by counting actual paychecks against a flat ss_gross_per_paycheck, which
    # compounds error across every raise in the year (the user's April raise alone
    # misdated the 2026 crossing by a full paycheck -- see forecast_engine.py).
    # ss_withheld_ytd / 0.062 recovers gross wages actually subject to SS,
    # already correct for every raise, with no reconstruction needed. Falls
    # back to the legacy ss_bonus_ytd method when unset.
    ss_withheld_ytd: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    ss_withheld_ytd_as_of: Mapped[date | None] = mapped_column(Date)
    # Debug-only: when on, bank sync writes the full raw SimpleFIN payload per
    # transaction to BankSyncRawSnapshot. Off by default -- see that model's
    # docstring for why this is a toggle, not a permanent column.
    debug_capture_raw_bank_data: Mapped[bool] = mapped_column(Boolean, default=False)
    transfer_increment: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("1000.00"))
    # The balance the 3-month projected low should stay above. Below it the
    # Dashboard and daily email show the low in amber; below $0, red. Null
    # means services/cushion.DEFAULT_CUSHION ($1,000). This is THE cushion: the
    # risk banner and the Wish List read it too.
    safety_cushion: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    # Highest Amazon default-rule version seeded for this user (see services/amazon/types.py).
    amazon_rules_seeded_version: Mapped[int | None] = mapped_column(Integer)
    # How the month is meant to balance, which changes whether the Savings
    # budget is a commitment. "save_monthly": the transfer is money you intend
    # to move out, so it leaves the spendable pool. "pull_from_savings": you
    # are not committing it -- an annual bonus funds the year -- so it stays in
    # the pool and Left to Spend reads higher by the savings budget.
    savings_strategy: Mapped[str] = mapped_column(String(32), default="save_monthly")

    # Whether an unset month inherits the all-months (month=0) budget for
    # assignable buckets (Food, Shopping...). Off by default: zero-based
    # budgeting starts each month unassigned and you assign it on purpose.
    # Committed lines (bills, Savings, Groceries) never depend on this.
    budget_carry_forward: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)

    linked_to_user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"))
    email: Mapped[str | None] = mapped_column(String(256))
    recovery_code_hash: Mapped[str | None] = mapped_column(String(256))
    recovery_code_created_at: Mapped[datetime | None] = mapped_column(DateTime)

    # Tax profile
    tax_filing_status: Mapped[str | None] = mapped_column(String(32))   # single | married_jointly | married_separately | head_of_household
    tax_state: Mapped[str | None] = mapped_column(String(2))            # 2-letter state code
    annual_salary: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    # Bonus forecasting (services/bonus_plans.py): the year annual_salary is
    # for, and the expected yearly raise in percent, so later years' salary
    # (and so a %-of-salary bonus) can be projected.
    annual_salary_year: Mapped[int | None] = mapped_column(Integer)
    annual_raise_pct: Mapped[Decimal | None] = mapped_column(Numeric(6, 3))
    # Bonus allocation (services/bonus_allocation.py): if a bonus can't cover
    # the fixed steps, all of it goes here (optionally rounded down) instead
    # of running the steps. Nullable -- unset means run the steps normally
    # even on a shortfall (each fixed step clamped to what remains).
    # use_alter=True + ondelete="SET NULL": accounts.user_id -> users.id
    # already exists, so this is a SECOND fk forming a cycle between the two
    # tables. Without use_alter, SQLAlchemy can't topologically sort the
    # tables for CREATE/DROP ("Can't sort tables ... unresolvable FK cycle").
    # Without ondelete="SET NULL", deleting a user cascades (via
    # User.accounts' delete-orphan below) into deleting their accounts
    # first, including whichever one this column still points at --
    # IntegrityError. SET NULL means the DB clears this column itself the
    # moment that account row is deleted, before the user row's own delete.
    bonus_shortfall_account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("accounts.id", use_alter=True, ondelete="SET NULL"),
    )
    bonus_shortfall_round_to: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    other_income: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    federal_withholding_ytd: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    state_withholding_ytd: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    # From the latest pay stub (Tax page): this period's federal/state
    # withholding, pre-tax payroll deductions (401k, HSA, premiums), and the
    # stub's pay date, which the *_withholding_ytd figures above are as of.
    # The tax estimate projects full-year withholding from these.
    federal_withheld_per_paycheck: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    state_withheld_per_paycheck: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    pretax_per_paycheck: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    tax_withholding_as_of: Mapped[date | None] = mapped_column(Date)
    # Itemized deductions (manually entered from tax documents)
    itemized_mortgage_interest: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    itemized_donations: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    itemized_salt: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    itemized_property_tax: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    itemized_other: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))

    # foreign_keys pins this to accounts.user_id -- bonus_shortfall_account_id
    # above is a SECOND fk from users to accounts (a chosen destination, not
    # ownership), which otherwise leaves SQLAlchemy unable to pick a join
    # condition for this relationship.
    accounts: Mapped[list[Account]] = relationship(
        back_populates="user", cascade="all, delete-orphan", foreign_keys="Account.user_id",
    )
    categories: Mapped[list[Category]] = relationship(back_populates="user", cascade="all, delete-orphan")
    recurring_items: Mapped[list[RecurringItem]] = relationship(back_populates="user", cascade="all, delete-orphan")
    transactions: Mapped[list[Transaction]] = relationship(back_populates="user", cascade="all, delete-orphan")
    credit_cards: Mapped[list[CreditCard]] = relationship(back_populates="user", cascade="all, delete-orphan")
    savings_transfers: Mapped[list[SavingsTransfer]] = relationship(back_populates="user", cascade="all, delete-orphan")
    buffer_transfer_rules: Mapped[list[BufferTransferRule]] = relationship(back_populates="user", cascade="all, delete-orphan")
    bonus_allocation_steps: Mapped[list["BonusAllocationStep"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", order_by="BonusAllocationStep.position",
    )
    budget_allocations: Mapped[list[BudgetAllocation]] = relationship(back_populates="user", cascade="all, delete-orphan")
    savings_goals: Mapped[list[SavingsGoal]] = relationship(back_populates="user", cascade="all, delete-orphan")
    manual_assets: Mapped[list[ManualAsset]] = relationship(back_populates="user", cascade="all, delete-orphan")
    manual_liabilities: Mapped[list[ManualLiability]] = relationship(back_populates="user", cascade="all, delete-orphan")
    net_worth_snapshots: Mapped[list[NetWorthSnapshot]] = relationship(back_populates="user", cascade="all, delete-orphan")
    forecast_scenarios: Mapped[list[ForecastScenario]] = relationship(back_populates="user", cascade="all, delete-orphan")
    planned_expenses: Mapped[list[PlannedExpense]] = relationship(back_populates="user", cascade="all, delete-orphan")
    monthly_forecast_snapshots: Mapped[list["MonthlyForecastSnapshot"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    metric_snapshots: Mapped[list["MetricSnapshot"]] = relationship(back_populates="user", cascade="all, delete-orphan")


# ── Accounts ─────────────────────────────────────────────────────────────────

class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    type: Mapped[AccountType] = mapped_column(Enum(AccountType), nullable=False)
    current_balance: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    # Retired (calc v6): no longer read; folded into users.safety_cushion by
    # database.migrate_cushions.
    low_balance_threshold: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    interest_rate: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # An emergency fund is savings you are deliberately not planning to spend,
    # so it must not pad any "can I cover this?" figure. the user's Money Market is
    # exactly this: counting it made the reserve look covered by $50,000.00
    # when only $20,000.00 was really available for it. Account TYPE can't
    # carry this -- money_market vs savings is about the product, not intent.
    is_emergency_fund: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    user: Mapped[User] = relationship(back_populates="accounts", foreign_keys="Account.user_id")
    transactions: Mapped[list[Transaction]] = relationship(back_populates="account")
    recurring_items: Mapped[list[RecurringItem]] = relationship(back_populates="account")
    outgoing_transfers: Mapped[list[SavingsTransfer]] = relationship(foreign_keys="SavingsTransfer.from_account_id", back_populates="from_account")
    incoming_transfers: Mapped[list[SavingsTransfer]] = relationship(foreign_keys="SavingsTransfer.to_account_id", back_populates="to_account")
    outgoing_buffer_rules: Mapped[list[BufferTransferRule]] = relationship(foreign_keys="BufferTransferRule.from_account_id", back_populates="from_account")
    incoming_buffer_rules: Mapped[list[BufferTransferRule]] = relationship(foreign_keys="BufferTransferRule.to_account_id", back_populates="to_account")
    card_payments: Mapped[list[CreditCardPayment]] = relationship(back_populates="checking_account")


# ── Categories ───────────────────────────────────────────────────────────────

class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    parent_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("categories.id"))
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    type: Mapped[CategoryType] = mapped_column(Enum(CategoryType), nullable=False)
    color: Mapped[str] = mapped_column(String(7), default="#6366f1")
    icon: Mapped[str | None] = mapped_column(String(64))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    rollover_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    rollover_balance: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("0"), server_default="0")
    tax_deductible: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Discretionary = spending the user can actually decide about this month
    # (Shopping, Food & Drinks, Entertainment). Fixed = committed before the
    # month starts (Mortgage, Tithe, Insurance). Mixing them made the
    # Spending page headline Mortgage $3,995 and Tithe $1,180 as if they were
    # choices, burying the ~$1,360 that is actually steerable. Mirrors the
    # discretionary grid in the user's spreadsheet ('2026 Overview'!E3:E8).
    is_discretionary: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    # Recurring tab: collapse this top-level category's bills into one group.
    # Display only; only counts on a top-level category.
    recurring_group: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)

    user: Mapped[User] = relationship(back_populates="categories")
    parent: Mapped[Category | None] = relationship(remote_side="Category.id", back_populates="children")
    children: Mapped[list[Category]] = relationship(back_populates="parent")
    transactions: Mapped[list[Transaction]] = relationship(back_populates="category")
    recurring_items: Mapped[list[RecurringItem]] = relationship(back_populates="category")
    card_transactions: Mapped[list[CreditCardTransaction]] = relationship(back_populates="category")
    budget_allocations: Mapped[list[BudgetAllocation]] = relationship(back_populates="category")


# ── Household Members ────────────────────────────────────────────────────────

class HouseholdMember(Base):
    """A person a recurring item can be tagged to (RecurringItem.owner_id)
    instead of always being generic 'Family' spending. linked_user_id
    optionally ties this member to an actual login -- nullable and unique so
    at most one household member row maps to any given login."""
    __tablename__ = "household_members"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    linked_user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ── Amazon order history ─────────────────────────────────────────────────────

class AmazonImport(Base):
    """One uploaded Amazon order-history file (zip or csv) for a household
    member. Deleting it removes the items and refunds it brought in."""
    __tablename__ = "amazon_imports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    member_id: Mapped[int] = mapped_column(Integer, ForeignKey("household_members.id"), nullable=False)
    imported_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    file_kind: Mapped[str] = mapped_column(String(8), nullable=False)  # "zip" | "csv"
    rows_read: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rows_added: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rows_updated: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rows_skipped: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    items: Mapped[list[AmazonOrderItem]] = relationship(cascade="all, delete-orphan", passive_deletes=True)
    refunds: Mapped[list[AmazonRefund]] = relationship(cascade="all, delete-orphan", passive_deletes=True)


class AmazonOrderItem(Base):
    __tablename__ = "amazon_order_items"
    __table_args__ = (UniqueConstraint("user_id", "member_id", "order_id", "line_no"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    member_id: Mapped[int] = mapped_column(Integer, ForeignKey("household_members.id"), nullable=False)
    import_id: Mapped[int] = mapped_column(Integer, ForeignKey("amazon_imports.id", ondelete="CASCADE"), nullable=False)
    order_id: Mapped[str] = mapped_column(String(32), nullable=False)
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    order_date: Mapped[date] = mapped_column(Date, nullable=False)
    ship_date: Mapped[date | None] = mapped_column(Date)
    asin: Mapped[str | None] = mapped_column(String(16))
    product_name: Mapped[str] = mapped_column(String(512), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    item_total: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    payment_last4: Mapped[str | None] = mapped_column(String(4))
    item_category_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("categories.id", ondelete="SET NULL"))
    # Context-only links: deleting the charge or category (a bank-sync
    # removal, a category delete) clears them rather than being blocked.
    matched_card_txn_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("credit_card_transactions.id", ondelete="SET NULL"))
    matched_txn_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("transactions.id", ondelete="SET NULL"))
    charge_date: Mapped[date | None] = mapped_column(Date)
    department: Mapped[str | None] = mapped_column(String(64))
    # Shipped to an address other than the buyer's usual one (a likely gift).
    # Only this flag is stored; the address itself never is.
    shipped_elsewhere: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)


class AmazonRefund(Base):
    __tablename__ = "amazon_refunds"
    __table_args__ = (UniqueConstraint("user_id", "member_id", "order_id", "line_no"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    member_id: Mapped[int] = mapped_column(Integer, ForeignKey("household_members.id"), nullable=False)
    import_id: Mapped[int] = mapped_column(Integer, ForeignKey("amazon_imports.id", ondelete="CASCADE"), nullable=False)
    order_id: Mapped[str] = mapped_column(String(32), nullable=False)
    # Index of this refund within its order, in file order: the export can
    # hold identical rows that are distinct refunds, so content can't dedupe.
    line_no: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    asin: Mapped[str] = mapped_column(String(16), default="", nullable=False)  # "" when unknown
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)  # positive
    refund_date: Mapped[date] = mapped_column(Date, nullable=False)
    matched_card_txn_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("credit_card_transactions.id", ondelete="SET NULL"))


class AmazonTypeRule(Base):
    """Keyword -> category rule for typing Amazon items."""
    __tablename__ = "amazon_type_rules"
    __table_args__ = (UniqueConstraint("user_id", "keyword"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    keyword: Mapped[str] = mapped_column(String(64), nullable=False)
    category_id: Mapped[int] = mapped_column(Integer, ForeignKey("categories.id", ondelete="CASCADE"), nullable=False)


class AmazonAsinType(Base):
    """Per-product (ASIN) category override for typing Amazon items."""
    __tablename__ = "amazon_asin_types"
    __table_args__ = (UniqueConstraint("user_id", "asin"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    asin: Mapped[str] = mapped_column(String(16), nullable=False)
    category_id: Mapped[int] = mapped_column(Integer, ForeignKey("categories.id", ondelete="CASCADE"), nullable=False)


# ── Recurring Items ───────────────────────────────────────────────────────────

class RecurringItem(Base):
    __tablename__ = "recurring_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id"), nullable=False)
    category_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("categories.id"))
    # Who this item's spending belongs to -- null means generic "Family"
    # spending (the default every existing item keeps). See
    # models.HouseholdMember.
    owner_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("household_members.id"))
    card_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("credit_cards.id"))
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    type: Mapped[RecurringType] = mapped_column(Enum(RecurringType), nullable=False)
    frequency: Mapped[RecurringFrequency] = mapped_column(Enum(RecurringFrequency), default=RecurringFrequency.monthly, nullable=False)
    # 1-31 for specific day; 0 = last day of month
    day_of_month: Mapped[int] = mapped_column(Integer, nullable=False)
    # 1-12 for yearly items: which month to fire in
    month_of_year: Mapped[int | None] = mapped_column(Integer)
    # Seasonal bills: comma-separated month numbers the item runs in, e.g.
    # "4,5,6,7,8,9,10,11" for lawn care. NULL = every month. Enforced in
    # forecast_engine._matches_schedule (see models.active_in_month).
    active_months: Mapped[str | None] = mapped_column(String(32))
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # When False, excluded from the day-by-day cash forecast
    # (build_forecast/build_quarters) -- for income that's real but already
    # spoken for the moment it lands (e.g. an annual bonus modeled as 1/12th
    # per month for budget planning), not sitting in checking waiting to be
    # spent. Also left out of the month's real cash (services/month_base:
    # the Recurring summary and, since 2026-11, the Dashboard's Leftover).
    # Defaults True so every existing item keeps forecasting exactly as
    # before.
    include_in_forecast: Mapped[bool] = mapped_column(Boolean, default=True)
    # 1-31: the day the real statement usually arrives for a monthly checking
    # expense (e.g. Duke Electric's statement lands around the 17th). Null
    # means no statement-date prompts for this item -- opt-in per item, since
    # most bills don't need one. Drives services/bill_prompts.py's "Bills to
    # confirm" window; clamped to the month length the same way day_of_month
    # already is (a 31 in February means Feb 28/29).
    statement_day: Mapped[int | None] = mapped_column(Integer)
    # "Amounts changed?" prompts (services/amount_drift.py). amount_varies:
    # the user said this item's amount swings on purpose, so never ask.
    # drift_dismissed_through: the date of the newest linked payment the user
    # already answered "Keep" for; the prompt stays quiet until a newer one.
    amount_varies: Mapped[bool] = mapped_column(Boolean, default=False)
    drift_dismissed_through: Mapped[date | None] = mapped_column(Date)
    # When true, the checking/card matchers (Task 2/4) accept the real
    # transaction anywhere in the item's due month instead of requiring it
    # near day_of_month.
    is_floating: Mapped[bool] = mapped_column(Boolean, default=False)
    # Contingency planning: whether this item keeps paying when a scenario
    # pauses discretionary spending. Defaults True (and backfills True/False
    # from the item's category) so every existing item keeps paying unless
    # it's rooted in a discretionary category. contingency_paused_at is set
    # when a contingency scenario pauses this item, null otherwise.
    is_essential: Mapped[bool] = mapped_column(Boolean, default=True)
    contingency_paused_at: Mapped[datetime | None] = mapped_column(DateTime)
    # A known future amount change (e.g. a mortgage payment dropping after an
    # escrow re-analysis) scheduled today without retroactively applying to
    # months before it takes effect. Task 2/3 (forecast engine, scheduler
    # sweep) read these; Task 4 adds the frontend UI. Both-or-neither --
    # enforced in RecurringCreate's model_validator and update_recurring's
    # merged-state check, not here, since the ORM layer allows partial
    # writes.
    pending_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    pending_amount_effective_date: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    user: Mapped[User] = relationship(back_populates="recurring_items")
    account: Mapped[Account] = relationship(back_populates="recurring_items")
    category: Mapped[Category | None] = relationship(back_populates="recurring_items")
    card: Mapped[CreditCard | None] = relationship(foreign_keys=[card_id])
    transactions: Mapped[list[Transaction]] = relationship(back_populates="recurring_item")


class BonusPlan(Base):
    """An annual bonus paid through a yearly income RecurringItem. The item
    carries the date, account and matching; the plan supplies each year's
    amount (services/bonus_plans.py)."""
    __tablename__ = "bonus_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    recurring_item_id: Mapped[int] = mapped_column(Integer, ForeignKey("recurring_items.id"), nullable=False, unique=True)
    target_pct: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False)
    # Which year's salary the % applies to: 1 = last year's, 3 = a grant that
    # vests over three years and pays on the salary from three years back.
    salary_lag_years: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    withholding_pct: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    recurring_item: Mapped[RecurringItem] = relationship()
    years: Mapped[list[BonusPlanYear]] = relationship(cascade="all, delete-orphan", order_by="BonusPlanYear.year")


class BonusPlanYear(Base):
    """A fixed gross amount for one year (e.g. a ramp year the employer states
    outright). Wins over the target-% formula."""
    __tablename__ = "bonus_plan_years"
    __table_args__ = (UniqueConstraint("plan_id", "year"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("bonus_plans.id", ondelete="CASCADE"), nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    gross_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)


class BonusAllocationStep(Base):
    """One step in the waterfall that moves part of a landed bonus straight
    to savings accounts, same day (services/bonus_allocation.py). `kind` is
    "fixed" (value = a dollar amount), "percent" (value = a percent of the
    bonus), "rest" (value is null -- whatever remains), or "keep" (money that
    stays in `account_id`, the source account: enough to cover that account's
    forecast low until the next bonus; value = optional extra dollar floor on
    top of the cushion, round_to rounds UP, default 1,000). `position` orders
    the waterfall; `round_to`, when set, floors a step's amount to a multiple
    of it."""
    __tablename__ = "bonus_allocation_steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)  # "fixed" | "percent" | "rest" | "keep"
    value: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    round_to: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))

    user: Mapped[User] = relationship(back_populates="bonus_allocation_steps")
    account: Mapped[Account] = relationship()


class BufferTransferRule(Base):
    """Conditional monthly transfer: if `to_account` would dip below
    `action_threshold` before the next check_day, transfer `increment`-sized
    steps from `from_account` until it clears `target_floor`."""
    __tablename__ = "buffer_transfer_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    from_account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id"), nullable=False)
    to_account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id"), nullable=False)
    action_threshold: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    target_floor: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    increment: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    check_day: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Optional sweep: on check_day, move whole `increment`s of what checking
    # holds above `sweep_ceiling` (at its lowest before the next check_day)
    # to `sweep_to_account`. Runs only while users.savings_strategy is
    # "save_monthly" -- see forecast_engine._compute_transfer_schedules.
    # No FK cycle here (nothing points back at this table), and the rule's
    # from/to relationships already make a user delete remove rule rows
    # before account rows; SET NULL is a second line of defence.
    sweep_ceiling: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    sweep_to_account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("accounts.id", ondelete="SET NULL"),
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    user: Mapped[User] = relationship(back_populates="buffer_transfer_rules")
    from_account: Mapped[Account] = relationship(foreign_keys=[from_account_id], back_populates="outgoing_buffer_rules")
    to_account: Mapped[Account] = relationship(foreign_keys=[to_account_id], back_populates="incoming_buffer_rules")
    sweep_to_account: Mapped[Account | None] = relationship(foreign_keys=[sweep_to_account_id])


# ── Transactions ──────────────────────────────────────────────────────────────

class Transaction(Base):
    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id"), nullable=False)
    category_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("categories.id"))
    recurring_item_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("recurring_items.id"))
    date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    # Day the purchase happened (Plaid authorized_date, SimpleFIN transacted_at);
    # `date` stays the posting date. NULL for CSV/manual rows. Read only by the
    # Daily view via spending_variable.effective_day.
    purchase_date: Mapped[date | None] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)  # positive=credit, negative=debit
    description: Mapped[str] = mapped_column(String(256), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    is_actual: Mapped[bool] = mapped_column(Boolean, default=True)
    source: Mapped[TransactionSource] = mapped_column(Enum(TransactionSource), default=TransactionSource.manual)
    # Upstream provider's own transaction id (SimpleFIN). NULL for manual entry
    # and CSV/OFX imports, which have no stable external identifier.
    external_id: Mapped[str | None] = mapped_column(String(128))
    # Set only on a row the Plaid cutover's cross-provider matching matched to
    # an existing SimpleFIN/CSV row instead of importing a duplicate -- the
    # Plaid transaction id ("plaid:<transaction_id>"), recorded here so a
    # later Plaid `modified` or `removed` event can still find this row by
    # id. NULL otherwise.
    alt_external_id: Mapped[str | None] = mapped_column(String(128))
    imported_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user: Mapped[User] = relationship(back_populates="transactions")
    account: Mapped[Account] = relationship(back_populates="transactions")
    category: Mapped[Category | None] = relationship(back_populates="transactions")
    recurring_item: Mapped[RecurringItem | None] = relationship(back_populates="transactions")


# ── Credit Cards ──────────────────────────────────────────────────────────────

class CreditCard(Base):
    __tablename__ = "credit_cards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    last_four: Mapped[str | None] = mapped_column(String(4))
    credit_limit: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    statement_day: Mapped[int] = mapped_column(Integer, nullable=False)  # 1-31
    due_day: Mapped[int] = mapped_column(Integer, nullable=False)        # 1-31
    current_balance: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    balance_due: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    next_payment_date: Mapped[date | None] = mapped_column(Date)
    # Plaid /liabilities/get's statement fields -- set when the issue date is
    # newer than what's stored (see the Statements step of the Plaid sync
    # design spec). NULL for a card that has never synced a statement from
    # Plaid.
    last_statement_issue_date: Mapped[date | None] = mapped_column(Date)
    minimum_payment_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    monthly_spend_estimate: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    pending_charges: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    payment_sent_pending_sync: Mapped[bool] = mapped_column(Boolean, default=False)
    payment_sent_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    pending_charges_updated_at: Mapped[datetime | None] = mapped_column(DateTime)
    # When the user last hand-confirmed balance_due itself. Unlike current_balance
    # (bank-synced, staleness tracked via balance_as_of below), balance_due
    # is manual-entry-only -- bank_sync_service.py never touches it -- so it
    # has no freshness signal of its own at all otherwise. Confirmed live
    # 2026-09-02: it sat at $0 (stale from a prior cycle) for the better
    # part of a week, silently distorting Left to Spend / Safety Margin,
    # with nothing surfacing that staleness until the numbers were diffed
    # against the user's spreadsheet by hand. Stamped by routers/credit_cards.py
    # on any real change, same pattern as pending_charges_updated_at.
    balance_due_updated_at: Mapped[datetime | None] = mapped_column(DateTime)
    # When we last had a reason to trust current_balance: either SimpleFIN's
    # own "balance-date" from a card-side sync, or the date of a checking-side
    # payment we matched to this card (import_service.py's payoff detection).
    # Bank aggregators sync checking transactions faster than they sync a
    # card issuer's own balance, so a card-side sync can report a balance
    # that's days stale relative to a payment checking already confirmed.
    # bank_sync_service.py refuses to regress this value with an older one --
    # see its _sync_link. NULL means "no freshness signal yet", which keeps
    # legacy behavior (always trust the synced balance) for cards that
    # predate this column or whose aggregator omits balance-date entirely.
    balance_as_of: Mapped[datetime | None] = mapped_column(DateTime)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    user: Mapped[User] = relationship(back_populates="credit_cards")
    payments: Mapped[list[CreditCardPayment]] = relationship(back_populates="card", cascade="all, delete-orphan")
    card_transactions: Mapped[list[CreditCardTransaction]] = relationship(back_populates="card", cascade="all, delete-orphan")
    imports: Mapped[list[CreditCardImport]] = relationship(back_populates="card", cascade="all, delete-orphan")


class CreditCardPayment(Base):
    __tablename__ = "credit_card_payments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    card_id: Mapped[int] = mapped_column(Integer, ForeignKey("credit_cards.id"), nullable=False)
    checking_account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id"), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    card: Mapped[CreditCard] = relationship(back_populates="payments")
    checking_account: Mapped[Account] = relationship(back_populates="card_payments")


class CreditCardTransaction(Base):
    __tablename__ = "credit_card_transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    card_id: Mapped[int] = mapped_column(Integer, ForeignKey("credit_cards.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    category_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("categories.id"))
    recurring_item_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("recurring_items.id"))
    import_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("credit_card_imports.id"))
    date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    # See Transaction.purchase_date.
    purchase_date: Mapped[date | None] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)  # positive=charge, negative=refund/credit
    merchant: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    source: Mapped[CardTransactionSource] = mapped_column(Enum(CardTransactionSource), default=CardTransactionSource.manual)
    # Upstream provider's own transaction id (SimpleFIN). NULL for manual entry
    # and CSV/OFX imports, which have no stable external identifier.
    external_id: Mapped[str | None] = mapped_column(String(128))
    # Set only on a row the Plaid cutover's cross-provider matching matched to
    # an existing SimpleFIN/CSV row instead of importing a duplicate -- see
    # Transaction.alt_external_id above. NULL otherwise.
    alt_external_id: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    card: Mapped[CreditCard] = relationship(back_populates="card_transactions")
    category: Mapped[Category | None] = relationship(back_populates="card_transactions")
    import_record: Mapped[CreditCardImport | None] = relationship(back_populates="transactions")


class CardPendingTransaction(Base):
    """What the card issuer currently lists as pending (not yet posted).
    Bank sync replaces a card's rows wholesale on every sync, so this is a
    snapshot, never history: a charge that posts drops out of the issuer's
    pending list and arrives as a CreditCardTransaction instead. Never counted
    as spending; its total is CreditCard.pending_charges."""
    __tablename__ = "card_pending_transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    card_id: Mapped[int] = mapped_column(Integer, ForeignKey("credit_cards.id", ondelete="CASCADE"), nullable=False, index=True)
    external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)  # positive=charge, negative=refund
    merchant: Mapped[str] = mapped_column(String(256), nullable=False)
    synced_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class AccountPendingTransaction(Base):
    """What the bank currently lists as pending on a checking account. A full
    snapshot from Plaid's `/transactions/get`, replaced wholesale on every
    Plaid sync (`/transactions/sync` only sends each pending row once, so it
    can't rebuild this list): a debit that posts drops out and arrives as a
    Transaction instead. Never counted as spending. The forecast subtracts
    the card-payment debits in it from checking until they post."""
    __tablename__ = "account_pending_transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)  # checking convention: negative=money out
    description: Mapped[str] = mapped_column(String(256), nullable=False)
    synced_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class CreditCardImport(Base):
    __tablename__ = "credit_card_imports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    card_id: Mapped[int] = mapped_column(Integer, ForeignKey("credit_cards.id"), nullable=False)
    imported_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    filename: Mapped[str] = mapped_column(String(256), nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    format: Mapped[ImportFormat] = mapped_column(Enum(ImportFormat), default=ImportFormat.generic)

    card: Mapped[CreditCard] = relationship(back_populates="imports")
    transactions: Mapped[list[CreditCardTransaction]] = relationship(back_populates="import_record")


# ── Savings Transfers ─────────────────────────────────────────────────────────

class SavingsTransfer(Base):
    __tablename__ = "savings_transfers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    from_account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id"), nullable=False)
    to_account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id"), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user: Mapped[User] = relationship(back_populates="savings_transfers")
    from_account: Mapped[Account] = relationship(foreign_keys=[from_account_id], back_populates="outgoing_transfers")
    to_account: Mapped[Account] = relationship(foreign_keys=[to_account_id], back_populates="incoming_transfers")


# ── Budget Allocations ────────────────────────────────────────────────────────

class BudgetAllocation(Base):
    __tablename__ = "budget_allocations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    category_id: Mapped[int] = mapped_column(Integer, ForeignKey("categories.id"), nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)  # 0 = all months
    budgeted_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    user: Mapped[User] = relationship(back_populates="budget_allocations")
    category: Mapped[Category] = relationship(back_populates="budget_allocations")


# ── Savings Goals ─────────────────────────────────────────────────────────────

class SavingsGoal(Base):
    __tablename__ = "savings_goals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    target_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    target_date: Mapped[date | None] = mapped_column(Date)
    linked_account_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("accounts.id"))
    current_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user: Mapped[User] = relationship(back_populates="savings_goals")
    linked_account: Mapped[Account | None] = relationship()


# ── Net Worth ────────────────────────────────────────────────────────────────

class ManualAsset(Base):
    __tablename__ = "manual_assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    asset_type: Mapped[str] = mapped_column(String(64), nullable=False)
    current_value: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    as_of_date: Mapped[date] = mapped_column(Date, nullable=False)

    user: Mapped[User] = relationship(back_populates="manual_assets")


class ManualLiability(Base):
    __tablename__ = "manual_liabilities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    liability_type: Mapped[str] = mapped_column(String(64), nullable=False)
    current_balance: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    as_of_date: Mapped[date] = mapped_column(Date, nullable=False)

    user: Mapped[User] = relationship(back_populates="manual_liabilities")


class NetWorthSnapshot(Base):
    __tablename__ = "net_worth_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    total_assets: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    total_liabilities: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    net_worth: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)

    user: Mapped[User] = relationship(back_populates="net_worth_snapshots")


# ── Forecast Scenarios ────────────────────────────────────────────────────────

class ForecastScenario(Base):
    __tablename__ = "forecast_scenarios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # "draft" until committed, "committed" after. A plain string rather than a
    # PyEnum because the value round-trips through the API as a string anyway
    # and the existing ALTER-TABLE-based schema upgrades have no enum support.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft", server_default="draft")
    committed_at: Mapped[datetime | None] = mapped_column(DateTime)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user: Mapped[User] = relationship(back_populates="forecast_scenarios")
    overrides: Mapped[list[ScenarioOverride]] = relationship(back_populates="scenario", cascade="all, delete-orphan")
    proposed_items: Mapped[list["ScenarioProposedItem"]] = relationship(
        back_populates="scenario", cascade="all, delete-orphan",
    )
    proposed_expenses: Mapped[list["ScenarioProposedExpense"]] = relationship(
        back_populates="scenario", cascade="all, delete-orphan",
    )


class BillAmountOverride(Base):
    """The real amount of one upcoming occurrence of a recurring bill.

    A RecurringItem carries a single typical amount, which is the right shape
    for planning but wrong the moment the actual bill arrives: the user's Duke
    Electric is modelled at $200.00/month while the statement due 2026-09-08
    is $250.00. Editing the recurring item itself would be lossy -- it would
    silently rewrite every future month to a number that is only true for
    September, and lose the estimate the forecast should fall back to
    afterwards.

    So the override is keyed to a single due_date and nothing else. The
    forecast substitutes `actual_amount` on that date and keeps using the
    item's own amount everywhere else.
    """
    __tablename__ = "bill_amount_overrides"
    __table_args__ = (
        UniqueConstraint("recurring_item_id", "due_date", name="uq_bill_override_item_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    recurring_item_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("recurring_items.id", ondelete="CASCADE"), nullable=False,
    )
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    actual_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    recurring_item: Mapped["RecurringItem"] = relationship()


class RecurringSkip(Base):
    """One month a floating RecurringItem is marked 'not this month' instead
    of matched to a real transaction. Keyed to (recurring_item_id, year,
    month) rather than a date -- a floating item has no fixed due date to
    key against, just the month it's expected to fire in."""
    __tablename__ = "recurring_skips"
    __table_args__ = (
        UniqueConstraint("recurring_item_id", "year", "month"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    recurring_item_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("recurring_items.id"), nullable=False,
    )
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class ScenarioOverride(Base):
    __tablename__ = "scenario_overrides"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scenario_id: Mapped[int] = mapped_column(Integer, ForeignKey("forecast_scenarios.id"), nullable=False)
    recurring_item_id: Mapped[int] = mapped_column(Integer, ForeignKey("recurring_items.id"), nullable=False)
    amount_delta: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    # The real item's amount at the moment this scenario was committed.
    # Committing an amount tweak EDITS the real item, so uncommit needs the
    # value it replaced -- a delta alone cannot be reversed safely if the
    # item was edited by hand in between.
    committed_previous_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))

    scenario: Mapped[ForecastScenario] = relationship(back_populates="overrides")
    recurring_item: Mapped[RecurringItem] = relationship()


# ── Planned Expenses ─────────────────────────────────────────────────────────

class PlannedDirection(str, PyEnum):
    outflow = "outflow"
    inflow = "inflow"


class PlannedExpense(Base):
    """A one-off, non-recurring event on a future date.

    `direction` makes this usable for money arriving as well as leaving. Before
    it, the forecast forced every row negative, so there was no way to model a
    known one-off inflow -- the user's April bonus ($30,000.00), Airbnb money from
    family, or an eBay payout, all of which his spreadsheet forecast carries as
    explicit rows. Recurring income belongs in RecurringItem; this is for
    one-time amounts. Defaults to `outflow`, so existing rows are unaffected.

    `card_id` lets an outflow be charged to a card instead of hitting checking
    on `expected_date` directly -- most of the user's one-off purchases (the Holland
    vacation, e.g.) go on a card, and checking only feels it later, on the
    card's next statement payoff. Nullable: unset means straight to checking
    (or `account_id`), same as before this field existed.
    """
    __tablename__ = "planned_expenses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    account_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("accounts.id"))
    card_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("credit_cards.id"))
    category_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("categories.id"))
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    expected_date: Mapped[date] = mapped_column(Date, nullable=False)
    direction: Mapped[PlannedDirection] = mapped_column(
        Enum(PlannedDirection), default=PlannedDirection.outflow, nullable=False,
    )
    notes: Mapped[str | None] = mapped_column(Text)
    # Funding. A large one-off usually isn't paid out of the month's cash
    # flow -- it's paid from savings -- and modelling the purchase without the
    # transfer makes checking dive on that day for money that was never
    # expected to come from there. Recording the funding source HERE, rather
    # than as a separate PlannedTransfer, is the whole point: the two dates
    # can't drift apart. the user moved the R2 purchase from 09-15 to 10-06 and its
    # standalone $24,000 transfer stayed behind, leaving three weeks of
    # forecast showing $38,120 of checking that was already spoken for.
    #
    # funding_amount is separate from `amount` because the transfer is usually
    # a round number that doesn't match the purchase to the cent ($24,000 moved
    # for a $23,000 car). Null means "move exactly the purchase amount".
    # funding_lead_days shifts the transfer earlier than the purchase, since
    # money generally has to land before it can be spent.
    funding_account_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("accounts.id"))
    funding_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    funding_lead_days: Mapped[int] = mapped_column(Integer, default=0)

    # Settlement. A one-off is a PREDICTION, so once its date passes it has
    # either happened (at some real amount, rarely the estimate) or it hasn't.
    # Leaving it in the list forever made the panel an archive of stale
    # guesses -- the user's April bonus still sat there in August. `settled_on`
    # marks it closed and `actual_amount` records what really moved, so the
    # estimate can be compared against reality instead of overwritten.
    settled_on: Mapped[date | None] = mapped_column(Date)
    actual_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))

    # Installment grouping (see docs/superpowers/specs/2026-11-20-split-one-off-installments-design.md).
    # Every leg in a split one-off shares `installment_group_id` -- the
    # anchor leg's own id. A refund-watch row (opened when a cleared leg is
    # cancelled) shares that same group id too, but is excluded from the
    # group-cancel cascade so cancelling the rest of the plan doesn't also
    # cancel its own refund expectation.
    installment_group_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("planned_expenses.id"),
    )
    is_refund_watch: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user: Mapped[User] = relationship(back_populates="planned_expenses")
    account: Mapped[Account | None] = relationship(foreign_keys=[account_id])
    funding_account: Mapped[Account | None] = relationship(foreign_keys=[funding_account_id])
    card: Mapped["CreditCard | None"] = relationship()
    category: Mapped[Category | None] = relationship()

    @property
    def is_settled(self) -> bool:
        return self.settled_on is not None


class ScenarioProposedItem(Base):
    """A RecurringItem that does not exist yet.

    Mirrors only the fields build_forecast actually reads, so a proposal can be
    materialized into a transient RecurringItem and walked by the same loop as
    a real one -- see forecast_engine.ScenarioProposal. `is_active` and
    `include_in_forecast` are absent on purpose: a proposal that exists is by
    definition both, and storing them would invite a proposal that silently
    does nothing.
    """
    __tablename__ = "scenario_proposed_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scenario_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("forecast_scenarios.id", ondelete="CASCADE"), nullable=False,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    type: Mapped[RecurringType] = mapped_column(Enum(RecurringType), nullable=False)
    frequency: Mapped[RecurringFrequency] = mapped_column(
        Enum(RecurringFrequency), nullable=False, default=RecurringFrequency.monthly,
    )
    day_of_month: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    month_of_year: Mapped[int | None] = mapped_column(Integer)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id"), nullable=False)
    card_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("credit_cards.id"))
    category_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("categories.id"))
    # Set by commit; read by uncommit to find the row it created.
    committed_recurring_item_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("recurring_items.id"),
    )

    scenario: Mapped[ForecastScenario] = relationship(back_populates="proposed_items")


class ScenarioProposedExpense(Base):
    """A PlannedExpense that does not exist yet. See ScenarioProposedItem."""
    __tablename__ = "scenario_proposed_expenses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scenario_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("forecast_scenarios.id", ondelete="CASCADE"), nullable=False,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    expected_date: Mapped[date] = mapped_column(Date, nullable=False)
    direction: Mapped[PlannedDirection] = mapped_column(
        Enum(PlannedDirection), nullable=False, default=PlannedDirection.outflow,
    )
    account_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("accounts.id"))
    card_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("credit_cards.id"))
    funding_account_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("accounts.id"))
    category_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("categories.id"))
    committed_planned_expense_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("planned_expenses.id"),
    )

    scenario: Mapped[ForecastScenario] = relationship(back_populates="proposed_expenses")


# ── Transaction Rules ─────────────────────────────────────────────────────────

class TransactionRule(Base):
    __tablename__ = "transaction_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    field: Mapped[RuleField] = mapped_column(Enum(RuleField), nullable=False)
    pattern_type: Mapped[RulePatternType] = mapped_column(Enum(RulePatternType), nullable=False)
    pattern: Mapped[str] = mapped_column(String(256), nullable=False)
    action: Mapped[RuleAction] = mapped_column(Enum(RuleAction), nullable=False)
    category_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("categories.id"))
    priority: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user: Mapped[User] = relationship()
    category: Mapped[Category | None] = relationship()


# ── Password Reset ───────────────────────────────────────────────────────────

class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user: Mapped[User] = relationship()


# ── Audit Log ─────────────────────────────────────────────────────────────────

class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)
    user_id: Mapped[int | None] = mapped_column(Integer)  # not FK — logs survive user deletion
    username: Mapped[str | None] = mapped_column(String(64))
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    path: Mapped[str] = mapped_column(String(256), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    body_summary: Mapped[str | None] = mapped_column(Text)


# ── Day Checkpoints ───────────────────────────────────────────────────────────

class ForecastDayCheckpoint(Base):
    __tablename__ = "forecast_day_checkpoints"
    __table_args__ = (UniqueConstraint("user_id", "account_id", "date"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id"), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    actual_balance: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    user: Mapped["User"] = relationship()
    account: Mapped["Account"] = relationship()


# ── Monthly Forecast Snapshots ────────────────────────────────────────────────

class MonthlyForecastSnapshot(Base):
    __tablename__ = "monthly_forecast_snapshots"
    __table_args__ = (UniqueConstraint("user_id", "account_id", "year", "month"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id"), nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    forecasted_open: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    forecasted_close: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    # The month's day-by-day forecast as it stood when first saved (see
    # services/forecast_baseline.py). JSON list of {"date", "projected_balance"}.
    # Never rewritten, so the Dashboard can show how far the month drifted
    # from what was expected rather than from a line that moves with every edit.
    taken_on: Mapped[date | None] = mapped_column(Date)
    daily_points: Mapped[str | None] = mapped_column(Text)
    snapshot_taken_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user: Mapped["User"] = relationship(back_populates="monthly_forecast_snapshots")
    account: Mapped["Account"] = relationship()


class MetricSnapshot(Base):
    """One recording of every headline figure (services/metric_history.py).
    `trigger` is why it was taken: sync, email, manual or calc_change.
    `sources_json` holds the pending rows and newest row ids it was computed from."""
    __tablename__ = "metric_snapshots"
    __table_args__ = (Index("ix_metric_snapshots_user_taken", "user_id", "taken_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    taken_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)  # naive UTC
    trigger: Mapped[str] = mapped_column(String(16), nullable=False)
    calc_version: Mapped[int] = mapped_column(Integer, nullable=False)
    as_of: Mapped[date] = mapped_column(Date, nullable=False)
    sources_json: Mapped[str] = mapped_column(Text, nullable=False)

    user: Mapped["User"] = relationship(back_populates="metric_snapshots")
    readings: Mapped[list["MetricReading"]] = relationship(
        back_populates="snapshot", cascade="all, delete-orphan", order_by="MetricReading.id",
    )


class MetricReading(Base):
    """One headline figure inside a snapshot, with its explain tree
    (`Explanation.model_dump_json()`) so the "why" survives later code changes."""
    __tablename__ = "metric_readings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("metric_snapshots.id", ondelete="CASCADE"), nullable=False, index=True,
    )
    metric_key: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(128), nullable=False)
    value: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    explain_json: Mapped[str] = mapped_column(Text, nullable=False)

    snapshot: Mapped["MetricSnapshot"] = relationship(back_populates="readings")


# ── Bank Sync (SimpleFIN + Plaid) ───────────────────────────────────────────

class BankConnectionStatus(str, PyEnum):
    active = "active"
    error = "error"
    disconnected = "disconnected"


class BankConnection(Base):
    __tablename__ = "bank_connections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    # Encrypted credential for whichever provider this connection uses: the
    # SimpleFIN access URL, or (provider="plaid") the Plaid access token.
    access_url_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[BankConnectionStatus] = mapped_column(Enum(BankConnectionStatus), default=BankConnectionStatus.active, nullable=False)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # "simplefin" | "plaid" -- which aggregator this connection talks to.
    # Existing rows default to "simplefin" so the column introduces Plaid
    # without changing any existing connection's behaviour.
    provider: Mapped[str] = mapped_column(String(16), default="simplefin", server_default="simplefin", nullable=False)
    # Plaid's item id, plain text -- it isn't a secret. NULL for a SimpleFIN
    # connection.
    plaid_item_id: Mapped[str | None] = mapped_column(String(128))
    # The Plaid /transactions/sync cursor. NULL until the first successful
    # sync; saved only after a page of that sync has committed.
    sync_cursor: Mapped[str | None] = mapped_column(Text)
    # Set on a Plaid connection that replaced a SimpleFIN one for the same
    # accounts -- see the Cutover section of the Plaid sync design spec.
    # NULL for a connection that was never part of a cutover.
    cutover_date: Mapped[date | None] = mapped_column(Date)

    user: Mapped["User"] = relationship()
    links: Mapped[list["BankConnectionAccountLink"]] = relationship(back_populates="connection", cascade="all, delete-orphan")


class BankConnectionAccountLink(Base):
    __tablename__ = "bank_connection_account_links"
    __table_args__ = (UniqueConstraint("connection_id", "simplefin_account_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    connection_id: Mapped[int] = mapped_column(Integer, ForeignKey("bank_connections.id"), nullable=False)
    # The provider's own account id for this link -- a SimpleFIN account id,
    # or (on a connection with provider="plaid") the Plaid account_id. Not
    # renamed when Plaid was added: both providers hand this straight
    # through unchanged, and renaming would touch every existing row and
    # reference for no behavioural gain.
    simplefin_account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    simplefin_account_name: Mapped[str] = mapped_column(String(256), nullable=False)
    local_account_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("accounts.id"))
    local_credit_card_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("credit_cards.id"))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # Sync skips an inactive link. The Plaid cutover deactivates a Chase
    # SimpleFIN link instead of deleting it, so a rollback just flips it
    # back on; a local account or card should have at most one active link
    # across both providers at a time.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1", nullable=False)

    connection: Mapped["BankConnection"] = relationship(back_populates="links")
    local_account: Mapped["Account | None"] = relationship()
    local_credit_card: Mapped["CreditCard | None"] = relationship()


class BankSyncRawSnapshot(Base):
    """The full, unmapped SimpleFIN transaction payload -- everything the bank
    actually sends, most of which SimpleFinTransaction discards down to
    id/posted/amount/description. Deliberately NOT a column on Transaction or
    CreditCardTransaction: only written when
    User.debug_capture_raw_bank_data is on, so it stays a debug capture
    the user can turn off, not a permanent widening of the core transaction
    tables (the user, 2026-08-14: "a setting to debug rather than a persistent
    feature"). Keyed on (user_id, external_id) with a fresh row on every
    sync overlap, so it never accumulates duplicates for the same
    transaction."""
    __tablename__ = "bank_sync_raw_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    external_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    raw_json: Mapped[str] = mapped_column(Text, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ── Planned Transfers ────────────────────────────────────────────────────────

class PlannedTransferStatus(str, PyEnum):
    pending = "pending"
    scheduled = "scheduled"
    verified = "verified"


class PlannedTransfer(Base):
    """A one-time, the user-confirmed transfer plan -- NOT automatic like
    BufferTransferRule. The app never moves money; this tracks a plan the user
    executes himself in his real bank, and never assumes it happened."""
    __tablename__ = "planned_transfers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    from_account_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("accounts.id"))
    to_account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id"), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    target_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[PlannedTransferStatus] = mapped_column(Enum(PlannedTransferStatus), default=PlannedTransferStatus.pending, nullable=False)
    suggested: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text)
    verified_transaction_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("transactions.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    user: Mapped["User"] = relationship()
    from_account: Mapped["Account | None"] = relationship(foreign_keys=[from_account_id])
    to_account: Mapped["Account"] = relationship(foreign_keys=[to_account_id])
    verified_transaction: Mapped["Transaction | None"] = relationship()


# ── Verification Flags ────────────────────────────────────────────────────────

class VerificationFlag(Base):
    __tablename__ = "verification_flags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    feature: Mapped[VerificationFeature] = mapped_column(Enum(VerificationFeature), nullable=False)
    # What `reference_id` points at, e.g. "account", "transaction",
    # "card_transaction" -- loose by design, each feature picks its own.
    reference_type: Mapped[str | None] = mapped_column(String(32))
    reference_id: Mapped[int | None] = mapped_column(Integer)
    # JSON snapshot of exactly what the app displayed at flag time (values,
    # not just ids, so the entry stays meaningful after the underlying data
    # changes). Stored as TEXT and (de)serialized at the API layer -- this
    # codebase has no precedent for a native JSON column type.
    observed_json: Mapped[str] = mapped_column(Text, nullable=False)
    expected_value: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    note: Mapped[str | None] = mapped_column(Text)
    status: Mapped[VerificationFlagStatus] = mapped_column(
        Enum(VerificationFlagStatus), default=VerificationFlagStatus.open, nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)

    user: Mapped["User"] = relationship()


class MerchantAlias(Base):
    """A user correction to merchant grouping.

    merchant_normalizer's heuristics will mis-group some bank's wording, and
    a wrong grouping nobody can fix is worse than no grouping at all -- the
    totals just quietly lie. `pattern` matches either a raw bank descriptor
    or the normalizer's own output, so a correction can target one specific
    descriptor when two things were wrongly merged, or the merged name when
    it simply needs renaming.
    """
    __tablename__ = "merchant_aliases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    pattern: Mapped[str] = mapped_column(String(256), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class RecurringDismissal(Base):
    """A triage suggestion the user said to stop showing.

    `pattern_key` is either a detector key (the normalized descriptor of a
    repeating charge the user marked "not recurring") or a duplicate pair key
    "dup:<low_id>:<high_id>" for two items the user said are distinct. Without
    this the inbox would re-offer the same answered question forever.
    """
    __tablename__ = "recurring_dismissals"
    __table_args__ = (UniqueConstraint("user_id", "pattern_key", name="uq_recurring_dismissal_user_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    pattern_key: Mapped[str] = mapped_column(String(256), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class AppSetting(Base):
    """Server configuration editable from the Settings page, overriding the
    matching .env default at runtime.

    Key/value rather than typed columns because the set of settings changes
    far more often than the schema should: adding one is a constant in
    app_settings.py, not a migration. Values are stored as TEXT and coerced
    on read by the accessor that knows the type.

    `is_secret` rows (currently just the SMTP password) are Fernet-encrypted
    at rest with the same key that protects bank tokens, and the API never
    returns them -- see routers/settings.py. A stolen budget.db therefore
    leaks no more than it did before this table existed.

    Deliberately NOT covering JWT_SECRET, the encryption key itself,
    DATABASE_URL, HOST/PORT or ALLOWED_ORIGINS: those are bootstrap values
    (needed before this table can be read), or rotating them from a web form
    would break the very session doing the rotating. app_settings.EDITABLE is
    the allowlist and the router refuses anything outside it.
    """
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)
    is_secret: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class SchedulerRun(Base):
    """One row per scheduled job name -- tracks whether it actually succeeded
    today, independent of whether APScheduler's own trigger fired. The Mac
    sleeping through 5am is not the only way a run goes missing: the trigger
    can fire on time and still fail (no network yet after waking). Two
    distinct failure shapes, two distinct fixes -- see main.py's
    `misfire_grace_time` (catches "didn't fire") and `_scheduler_sweep`
    (catches "fired but failed, or fired never at all") -- both consult this
    table before writing to it."""
    __tablename__ = "scheduler_runs"

    job_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str | None] = mapped_column(Text)


# ── Adventures (trip planning with points) ───────────────────────────────────
# All additive tables, created by create_all: no existing table is altered.
# A committed trip's cash cost reaches the Forecast as ordinary PlannedExpense
# rows (linked from TripItem.planned_expense_id), so forecast_engine is
# untouched. Spec: docs/superpowers/specs/2026-10-01-adventures-design.md


class LoyaltyKind(str, PyEnum):
    bank = "bank"
    airline = "airline"
    hotel = "hotel"
    other = "other"


class TripStatus(str, PyEnum):
    planning = "planning"
    committed = "committed"
    done = "done"


class TripCategory(str, PyEnum):
    getting_there = "getting_there"
    staying = "staying"
    daily = "daily"
    before = "before"
    while_there = "while_there"


class TripPricing(str, PyEnum):
    flat = "flat"
    per_day = "per_day"
    per_night = "per_night"
    per_person = "per_person"
    per_person_day = "per_person_day"


class TripPayment(str, PyEnum):
    cash = "cash"
    points = "points"
    mix = "mix"


class LoyaltyProgram(Base):
    __tablename__ = "loyalty_programs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[LoyaltyKind] = mapped_column(Enum(LoyaltyKind), nullable=False)
    balance: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    balance_updated_at: Mapped[datetime | None] = mapped_column(DateTime)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class TransferPartner(Base):
    __tablename__ = "transfer_partners"
    __table_args__ = (UniqueConstraint("user_id", "from_program_id", "to_program_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    from_program_id: Mapped[int] = mapped_column(Integer, ForeignKey("loyalty_programs.id"), nullable=False)
    to_program_id: Mapped[int] = mapped_column(Integer, ForeignKey("loyalty_programs.id"), nullable=False)
    ratio: Mapped[Decimal] = mapped_column(Numeric(8, 4), default=Decimal("1"), nullable=False)
    bonus_pct: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    bonus_ends_on: Mapped[date | None] = mapped_column(Date)

    from_program: Mapped[LoyaltyProgram] = relationship(foreign_keys=[from_program_id])
    to_program: Mapped[LoyaltyProgram] = relationship(foreign_keys=[to_program_id])


class Trip(Base):
    __tablename__ = "trips"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    destination: Mapped[str | None] = mapped_column(String(128))
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    travelers: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[TripStatus] = mapped_column(Enum(TripStatus), default=TripStatus.planning, nullable=False)
    default_card_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("credit_cards.id"))
    fund_goal_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("savings_goals.id"))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    items: Mapped[list["TripItem"]] = relationship(
        back_populates="trip", cascade="all, delete-orphan", order_by="TripItem.sort_order",
    )


class TripItem(Base):
    __tablename__ = "trip_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trip_id: Mapped[int] = mapped_column(Integer, ForeignKey("trips.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    category: Mapped[TripCategory] = mapped_column(Enum(TripCategory), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    pricing: Mapped[TripPricing] = mapped_column(Enum(TripPricing), default=TripPricing.flat, nullable=False)
    unit_cash: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    payment: Mapped[TripPayment] = mapped_column(Enum(TripPayment), default=TripPayment.cash, nullable=False)
    points_program_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("loyalty_programs.id"))
    points_price: Mapped[int | None] = mapped_column(Integer)
    cash_copay: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("0"), nullable=False)
    mix_cash: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    charge_date: Mapped[date | None] = mapped_column(Date)
    card_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("credit_cards.id"))
    transfer_from_program_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("loyalty_programs.id"))
    transfer_points: Mapped[int | None] = mapped_column(Integer)
    is_paid: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    planned_expense_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("planned_expenses.id"))
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    trip: Mapped[Trip] = relationship(back_populates="items")


class ChecklistTemplateItem(Base):
    __tablename__ = "checklist_template_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    category: Mapped[TripCategory] = mapped_column(Enum(TripCategory), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    pricing: Mapped[TripPricing] = mapped_column(Enum(TripPricing), default=TripPricing.flat, nullable=False)
    unit_cash: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


# ── Wish List ────────────────────────────────────────────────────────────────
# Additive tables on top of forecast_scenarios (each scenario is a wish item;
# its proposed items/expenses/overrides stay the item's building blocks).
# Spec: docs/superpowers/specs/2026-10-07-wish-list-design.md


class WishMethod(str, PyEnum):
    full_checking = "full_checking"
    full_card = "full_card"
    financed = "financed"


class WishItem(Base):
    __tablename__ = "wish_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    scenario_id: Mapped[int] = mapped_column(Integer, ForeignKey("forecast_scenarios.id"), nullable=False, unique=True)
    rank: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("0"), nullable=False)
    trade_in_value: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("0"), nullable=False)
    trade_in_on: Mapped[date | None] = mapped_column(Date)
    target_date: Mapped[date | None] = mapped_column(Date)
    plan_option_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("wish_options.id", use_alter=True, ondelete="SET NULL"))

    scenario: Mapped["ForecastScenario"] = relationship()
    options: Mapped[list["WishOption"]] = relationship(
        back_populates="item", cascade="all, delete-orphan", order_by="WishOption.sort_order",
        foreign_keys="WishOption.wish_item_id",
    )


class WishOption(Base):
    __tablename__ = "wish_options"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    wish_item_id: Mapped[int] = mapped_column(Integer, ForeignKey("wish_items.id"), nullable=False)
    label: Mapped[str] = mapped_column(String(64), nullable=False)
    method: Mapped[WishMethod] = mapped_column(Enum(WishMethod), nullable=False)
    card_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("credit_cards.id"))
    months: Mapped[int | None] = mapped_column(Integer)
    apr: Mapped[Decimal | None] = mapped_column(Numeric(6, 3))
    down_payment: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("0"), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    item: Mapped[WishItem] = relationship(back_populates="options", foreign_keys=[wish_item_id])


class WishCommitRow(Base):
    __tablename__ = "wish_commit_rows"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    wish_item_id: Mapped[int] = mapped_column(Integer, ForeignKey("wish_items.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)  # planned_expense | recurring_item
    row_id: Mapped[int] = mapped_column(Integer, nullable=False)


class WishSettings(Base):
    __tablename__ = "wish_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, unique=True)
    # Retired (calc v6): no longer read; see users.safety_cushion.
    cushion: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
