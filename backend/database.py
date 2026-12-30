import logging

from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from backend.config import settings


engine = create_engine(
    settings.DATABASE_URL,
    connect_args={"check_same_thread": False} if "sqlite" in settings.DATABASE_URL else {},
)

# Enable WAL mode and foreign keys for SQLite
if "sqlite" in settings.DATABASE_URL:
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def create_tables():
    Base.metadata.create_all(bind=engine)


def rename_utilities_to_home(conn) -> None:
    """Utilities → Home, in place, so every link to the row keeps working.

    Only the Utilities that sits under a top-level Necessities, and only when
    that parent has no Home child already -- running twice, or on a database
    where someone already made Home by hand, must be a no-op rather than
    producing two Homes.
    """
    conn.execute(text("""
        UPDATE categories SET name = 'Home'
        WHERE name = 'Utilities'
          AND parent_id IN (
              SELECT id FROM categories WHERE name = 'Necessities' AND parent_id IS NULL
          )
          AND NOT EXISTS (
              SELECT 1 FROM categories AS sib
              WHERE sib.parent_id = categories.parent_id AND sib.name = 'Home'
          )
    """))


def ensure_health_category(conn) -> None:
    """Every top-level Necessities gets a Health child.

    An existing Healthcare there is renamed in place (links keep working);
    otherwise Health is created, last in sort order. Committed spending, not
    an assignable bucket, so is_discretionary stays 0. Idempotent: a parent
    that already has Health is left alone, Healthcare included.
    """
    conn.execute(text("""
        UPDATE categories SET name = 'Health'
        WHERE name = 'Healthcare'
          AND parent_id IN (
              SELECT id FROM categories WHERE name = 'Necessities' AND parent_id IS NULL
          )
          AND NOT EXISTS (
              SELECT 1 FROM categories AS sib
              WHERE sib.parent_id = categories.parent_id AND sib.name = 'Health'
          )
    """))
    conn.execute(text("""
        INSERT INTO categories (
            user_id, parent_id, name, type, color, icon, sort_order,
            rollover_enabled, rollover_balance, tax_deductible, is_discretionary
        )
        SELECT n.user_id, n.id, 'Health', 'expense', '#1e3a8a', 'heart',
               COALESCE((SELECT MAX(c.sort_order) + 1 FROM categories AS c WHERE c.parent_id = n.id), 0),
               0, 0, 0, 0
        FROM categories AS n
        WHERE n.name = 'Necessities' AND n.parent_id IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM categories AS s WHERE s.parent_id = n.id AND s.name = 'Health'
          )
    """))


def upgrade_categories():
    """One-time rename: 'Tithing / Giving' → 'Charity'; remove orphan 'Charity' sub-category."""
    with engine.connect() as conn:
        try:
            conn.execute(text(
                "UPDATE categories SET name = 'Charity' WHERE name = 'Tithing / Giving' AND parent_id IS NULL"
            ))
            conn.commit()
            conn.execute(text("""
                DELETE FROM categories
                WHERE name = 'Charity'
                  AND parent_id IN (
                      SELECT id FROM categories WHERE name = 'Charity' AND parent_id IS NULL
                  )
            """))
            conn.commit()
            rename_utilities_to_home(conn)
            conn.commit()
            ensure_health_category(conn)
            conn.commit()
        except Exception:
            conn.rollback()


# Amazon tables a startup may rebuild, children before parents. None of them
# is referenced by another table, so dropping one never trips a foreign key.
AMAZON_REBUILDABLE_TABLES = ("amazon_order_items", "amazon_refunds", "amazon_type_rules", "amazon_asin_types")


def _table_is_outdated(conn, table) -> bool:
    """True when an existing table lacks a column the model has, or its
    foreign keys' ON DELETE actions differ from the model's. SQLite can't
    ALTER either, so such a table only changes by being rebuilt."""
    cols = {r[1] for r in conn.execute(text(f"PRAGMA table_info({table.name})"))}
    if not cols:
        return False  # not created yet; create_all makes it in the final shape
    if {c.name for c in table.columns} - cols:
        return True
    actual = {(r[3], r[2], (r[6] or "NO ACTION").upper())
              for r in conn.execute(text(f"PRAGMA foreign_key_list({table.name})"))}
    wanted = {(fk.parent.name, fk.column.table.name, (fk.ondelete or "NO ACTION").upper())
              for fk in table.foreign_keys}
    return actual != wanted


def rebuild_amazon_tables_if_old(engine_=None) -> None:
    """Bring the Amazon tables to the model's shape when they were created by
    an earlier version (refunds keyed without line_no, items without
    department, links without ON DELETE). Only an EMPTY outdated table is
    dropped and recreated; one holding rows is never touched, only logged."""
    from backend import models

    eng = engine_ or engine
    rebuilt = []
    with eng.connect() as conn:
        for name in AMAZON_REBUILDABLE_TABLES:
            table = models.Base.metadata.tables[name]
            if not _table_is_outdated(conn, table):
                continue
            if conn.execute(select(func.count()).select_from(table)).scalar():
                logging.getLogger(__name__).warning(
                    "%s has rows in an older shape; left as is (not rebuilt)", name)
                continue
            table.drop(bind=conn)
            rebuilt.append(table)
        conn.commit()
    if rebuilt:
        Base.metadata.create_all(bind=eng, tables=rebuilt)


def upgrade_schema():
    """Add new columns to existing tables. Ignores errors for already-existing columns."""
    rebuild_amazon_tables_if_old(engine)
    stmts = [
        "ALTER TABLE accounts ADD COLUMN low_balance_threshold NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN role VARCHAR(10) DEFAULT 'admin'",
        "ALTER TABLE recurring_items ADD COLUMN frequency VARCHAR(10) DEFAULT 'monthly'",
        "ALTER TABLE recurring_items ADD COLUMN month_of_year INTEGER",
        "ALTER TABLE categories ADD COLUMN rollover_enabled BOOLEAN DEFAULT 0",
        "ALTER TABLE categories ADD COLUMN rollover_balance NUMERIC(14,2) DEFAULT 0",
        "ALTER TABLE users ADD COLUMN ss_gross_per_paycheck NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN ss_wage_base NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN ss_bonus_ytd NUMERIC(14,2)",
        "ALTER TABLE recurring_items ADD COLUMN card_id INTEGER",
        "ALTER TABLE users ADD COLUMN linked_to_user_id INTEGER",
        "ALTER TABLE users ADD COLUMN email TEXT",
        "ALTER TABLE accounts ADD COLUMN interest_rate NUMERIC(14,4)",
        "ALTER TABLE categories ADD COLUMN tax_deductible BOOLEAN DEFAULT 0",
        "ALTER TABLE credit_cards ADD COLUMN next_payment_date DATE",
        "ALTER TABLE planned_expenses ADD COLUMN account_id INTEGER REFERENCES accounts(id)",
        "ALTER TABLE planned_expenses ADD COLUMN installment_group_id INTEGER REFERENCES planned_expenses(id)",
        "ALTER TABLE planned_expenses ADD COLUMN is_refund_watch BOOLEAN DEFAULT 0",
        "ALTER TABLE credit_cards ADD COLUMN monthly_spend_estimate NUMERIC(14,2)",
        """CREATE TABLE IF NOT EXISTS transaction_rules (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name VARCHAR(128) NOT NULL,
            field VARCHAR(20) NOT NULL,
            pattern_type VARCHAR(20) NOT NULL,
            pattern VARCHAR(256) NOT NULL,
            action VARCHAR(20) NOT NULL,
            category_id INTEGER REFERENCES categories(id),
            priority INTEGER DEFAULT 0,
            is_active BOOLEAN DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""",
        "ALTER TABLE users ADD COLUMN tax_filing_status VARCHAR(32)",
        "ALTER TABLE users ADD COLUMN tax_state VARCHAR(2)",
        "ALTER TABLE users ADD COLUMN annual_salary NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN other_income NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN federal_withholding_ytd NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN state_withholding_ytd NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN itemized_mortgage_interest NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN itemized_donations NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN itemized_salt NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN itemized_property_tax NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN itemized_other NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN recovery_code_hash TEXT",
        "ALTER TABLE users ADD COLUMN recovery_code_created_at DATETIME",
        """CREATE TABLE IF NOT EXISTS forecast_day_checkpoints (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            date DATE NOT NULL,
            actual_balance NUMERIC(14,2) NOT NULL,
            note TEXT,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, account_id, date)
        )""",
        """CREATE TABLE IF NOT EXISTS monthly_forecast_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            year INTEGER NOT NULL,
            month INTEGER NOT NULL,
            forecasted_open NUMERIC(14,2) NOT NULL,
            forecasted_close NUMERIC(14,2) NOT NULL,
            snapshot_taken_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, account_id, year, month)
        )""",
        "ALTER TABLE credit_cards ADD COLUMN pending_charges NUMERIC(14,2) DEFAULT 0",
        "ALTER TABLE transactions ADD COLUMN external_id VARCHAR(128)",
        "ALTER TABLE credit_card_transactions ADD COLUMN external_id VARCHAR(128)",
        "ALTER TABLE recurring_items ADD COLUMN include_in_forecast BOOLEAN DEFAULT 1",
        "ALTER TABLE users ADD COLUMN transfer_increment NUMERIC(14,2) DEFAULT 1000.00",
        "ALTER TABLE accounts ADD COLUMN is_emergency_fund BOOLEAN DEFAULT 0",
        """CREATE TABLE IF NOT EXISTS bill_amount_overrides (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            recurring_item_id INTEGER NOT NULL REFERENCES recurring_items(id) ON DELETE CASCADE,
            due_date DATE NOT NULL,
            actual_amount NUMERIC(14,2) NOT NULL,
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (recurring_item_id, due_date)
        )""",
        "ALTER TABLE users ADD COLUMN savings_strategy VARCHAR(32) DEFAULT 'save_monthly'",
        "ALTER TABLE planned_expenses ADD COLUMN settled_on DATE",
        "ALTER TABLE planned_expenses ADD COLUMN funding_account_id INTEGER REFERENCES accounts(id)",
        "ALTER TABLE planned_expenses ADD COLUMN funding_amount NUMERIC(14,2)",
        "ALTER TABLE planned_expenses ADD COLUMN funding_lead_days INTEGER DEFAULT 0",
        "ALTER TABLE planned_expenses ADD COLUMN actual_amount NUMERIC(14,2)",
        """CREATE TABLE IF NOT EXISTS planned_transfers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            from_account_id INTEGER REFERENCES accounts(id),
            to_account_id INTEGER NOT NULL REFERENCES accounts(id),
            amount NUMERIC(14,2) NOT NULL,
            target_date DATE NOT NULL,
            status VARCHAR(10) NOT NULL DEFAULT 'pending',
            suggested BOOLEAN DEFAULT 0,
            notes TEXT,
            verified_transaction_id INTEGER REFERENCES transactions(id),
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS verification_flags (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            feature VARCHAR(20) NOT NULL,
            reference_type VARCHAR(32),
            reference_id INTEGER,
            observed_json TEXT NOT NULL,
            expected_value NUMERIC(14,2),
            note TEXT,
            status VARCHAR(10) NOT NULL DEFAULT 'open',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            resolved_at DATETIME
        )""",
        # Lets a planned event be money coming IN, not just going out. Defaults
        # to 'outflow' so every existing row keeps its current behaviour.
        "ALTER TABLE planned_expenses ADD COLUMN direction VARCHAR(8) DEFAULT 'outflow'",
        # Lets a one-off expense be charged to a card instead of hitting
        # checking directly -- most of the user's planned purchases go on a card.
        "ALTER TABLE planned_expenses ADD COLUMN card_id INTEGER REFERENCES credit_cards(id)",
        # SS wage-base checkpoint, read straight off a pay stub's YTD
        # withholding line -- see models.py's User docstring comment.
        "ALTER TABLE users ADD COLUMN ss_withheld_ytd NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN ss_withheld_ytd_as_of DATE",
        # Debug-only raw bank-sync payload capture -- see BankSyncRawSnapshot.
        "ALTER TABLE users ADD COLUMN debug_capture_raw_bank_data BOOLEAN DEFAULT 0",
        "ALTER TABLE users ADD COLUMN budget_carry_forward BOOLEAN NOT NULL DEFAULT 0",
        "ALTER TABLE categories ADD COLUMN is_discretionary BOOLEAN DEFAULT 0",
        "ALTER TABLE categories ADD COLUMN recurring_group BOOLEAN DEFAULT 0",
        "ALTER TABLE credit_cards ADD COLUMN payment_sent_pending_sync BOOLEAN DEFAULT 0",
        "ALTER TABLE credit_cards ADD COLUMN payment_sent_amount NUMERIC(14,2)",
        "ALTER TABLE credit_cards ADD COLUMN pending_charges_updated_at DATETIME",
        # Bank-sync staleness guard for credit-card balances -- see
        # CreditCard.balance_as_of in models.py for the full rationale.
        "ALTER TABLE credit_cards ADD COLUMN balance_as_of DATETIME",
        # Freshness stamp for the manual-only balance_due field -- see
        # CreditCard.balance_due_updated_at in models.py for the full
        # rationale.
        "ALTER TABLE credit_cards ADD COLUMN balance_due_updated_at DATETIME",
        # SchedulerRun, BankSyncRawSnapshot and AppSetting are brand-new
        # tables, created automatically by create_tables()'s
        # Base.metadata.create_all -- no ALTER TABLE needed for them.
        # What-if scenarios: a scenario can now propose items that do not
        # exist yet, and remember what it created so it can be uncommitted.
        "ALTER TABLE forecast_scenarios ADD COLUMN status VARCHAR(16) DEFAULT 'draft'",
        "ALTER TABLE forecast_scenarios ADD COLUMN committed_at DATETIME",
        "ALTER TABLE forecast_scenarios ADD COLUMN notes TEXT",
        "ALTER TABLE scenario_overrides ADD COLUMN committed_previous_amount NUMERIC(14,2)",
        """CREATE TABLE IF NOT EXISTS scenario_proposed_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scenario_id INTEGER NOT NULL REFERENCES forecast_scenarios(id) ON DELETE CASCADE,
            name VARCHAR(128) NOT NULL,
            amount NUMERIC(14,2) NOT NULL,
            type VARCHAR(32) NOT NULL,
            frequency VARCHAR(10) NOT NULL DEFAULT 'monthly',
            day_of_month INTEGER NOT NULL DEFAULT 1,
            month_of_year INTEGER,
            start_date DATE NOT NULL,
            end_date DATE,
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            card_id INTEGER REFERENCES credit_cards(id),
            category_id INTEGER REFERENCES categories(id),
            committed_recurring_item_id INTEGER REFERENCES recurring_items(id)
        )""",
        """CREATE TABLE IF NOT EXISTS scenario_proposed_expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scenario_id INTEGER NOT NULL REFERENCES forecast_scenarios(id) ON DELETE CASCADE,
            name VARCHAR(128) NOT NULL,
            amount NUMERIC(14,2) NOT NULL,
            expected_date DATE NOT NULL,
            direction VARCHAR(8) NOT NULL DEFAULT 'outflow',
            account_id INTEGER REFERENCES accounts(id),
            card_id INTEGER REFERENCES credit_cards(id),
            funding_account_id INTEGER REFERENCES accounts(id),
            category_id INTEGER REFERENCES categories(id),
            committed_planned_expense_id INTEGER REFERENCES planned_expenses(id)
        )""",
        "ALTER TABLE monthly_forecast_snapshots ADD COLUMN taken_on DATE",
        "ALTER TABLE monthly_forecast_snapshots ADD COLUMN daily_points TEXT",
        # Statement-date prompts ("Bills to confirm") -- see
        # services/bill_prompts.py and RecurringItem.statement_day.
        "ALTER TABLE recurring_items ADD COLUMN statement_day INTEGER",
        # "Amounts changed?" prompts -- see services/amount_drift.py.
        "ALTER TABLE recurring_items ADD COLUMN amount_varies BOOLEAN DEFAULT 0",
        "ALTER TABLE recurring_items ADD COLUMN drift_dismissed_through DATE",
        # Bonus forecasting -- see services/bonus_plans.py. bonus_plans and
        # bonus_plan_years are new tables, created by create_all.
        "ALTER TABLE users ADD COLUMN annual_salary_year INTEGER",
        "ALTER TABLE users ADD COLUMN annual_raise_pct NUMERIC(6,3)",
        # Bonus allocation -- see services/bonus_allocation.py. bonus_allocation_steps
        # is a new table, created by create_all.
        "ALTER TABLE users ADD COLUMN bonus_shortfall_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL",
        "ALTER TABLE users ADD COLUMN bonus_shortfall_round_to NUMERIC(14,2)",
        # "Keep checking at the right level" sweep -- see
        # forecast_engine._compute_transfer_schedules.
        "ALTER TABLE buffer_transfer_rules ADD COLUMN sweep_ceiling NUMERIC(14,2)",
        "ALTER TABLE buffer_transfer_rules ADD COLUMN sweep_to_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL",
        # Plaid as a second bank-sync provider alongside SimpleFIN -- see
        # models.py's BankConnection/BankConnectionAccountLink/CreditCard and
        # docs/superpowers/specs/2026-10-25-plaid-sync-design.md.
        "ALTER TABLE bank_connections ADD COLUMN provider VARCHAR(16) NOT NULL DEFAULT 'simplefin'",
        "ALTER TABLE bank_connections ADD COLUMN plaid_item_id VARCHAR(128)",
        "ALTER TABLE bank_connections ADD COLUMN sync_cursor TEXT",
        "ALTER TABLE bank_connections ADD COLUMN cutover_date DATE",
        "ALTER TABLE bank_connection_account_links ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1",
        "ALTER TABLE credit_cards ADD COLUMN last_statement_issue_date DATE",
        "ALTER TABLE credit_cards ADD COLUMN minimum_payment_amount NUMERIC(14,2)",
        "ALTER TABLE transactions ADD COLUMN alt_external_id VARCHAR(128)",
        "ALTER TABLE credit_card_transactions ADD COLUMN alt_external_id VARCHAR(128)",
        # Tax-page pay-stub inputs -- see services/tax_service.py estimate_taxes.
        "ALTER TABLE users ADD COLUMN federal_withheld_per_paycheck NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN state_withheld_per_paycheck NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN pretax_per_paycheck NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN tax_withholding_as_of DATE",
        "ALTER TABLE users ADD COLUMN safety_cushion NUMERIC(14,2)",
        "ALTER TABLE users ADD COLUMN amazon_rules_seeded_version INTEGER",
        # Floating recurring expenses -- see models.py's RecurringItem.is_floating
        # and CreditCardTransaction.recurring_item_id, and
        # docs/superpowers/specs/2026-11-15-floating-recurring-expenses-design.md.
        # RecurringSkip is a brand-new table, created by create_all -- no
        # ALTER entry needed for it.
        "ALTER TABLE recurring_items ADD COLUMN is_floating BOOLEAN DEFAULT 0",
        "ALTER TABLE credit_card_transactions ADD COLUMN recurring_item_id INTEGER REFERENCES recurring_items(id)",
        # Household member owner tags -- see models.py's HouseholdMember and
        # RecurringItem.owner_id. household_members itself is new, so it needs
        # no ALTER entry -- create_tables() makes it.
        "ALTER TABLE recurring_items ADD COLUMN owner_id INTEGER REFERENCES household_members(id)",
        # Contingency planning -- see models.py's RecurringItem.is_essential
        # and docs/superpowers/sdd/2026-11-16-contingency-planning-plan.
        # is_essential has its own ALTER+backfill block below, not here --
        # unlike every other line in this list, its backfill must run only
        # once (see that block's comment).
        "ALTER TABLE recurring_items ADD COLUMN contingency_paused_at DATETIME",
        # Scheduled future amount change -- see models.py's RecurringItem.
        # pending_amount/pending_amount_effective_date and
        # docs/superpowers/sdd/2026-11-16-recurring-pending-amount-change-plan.
        # Needs no backfill (unlike is_essential above): every existing row's
        # correct default is NULL -- no row has a scheduled change yet.
        "ALTER TABLE recurring_items ADD COLUMN pending_amount NUMERIC(14,2)",
        "ALTER TABLE recurring_items ADD COLUMN pending_amount_effective_date DATE",
        # Seasonal recurring bills -- see models.RecurringItem.active_months.
        # NULL (every month) is every existing row's correct value.
        "ALTER TABLE recurring_items ADD COLUMN active_months VARCHAR(32)",
        # Amazon order-history item department (see models.AmazonOrderItem).
        # Already present once rebuild_amazon_tables_if_old has rebuilt the
        # table; then this fails as a duplicate column and is skipped.
        "ALTER TABLE amazon_order_items ADD COLUMN department VARCHAR(64)",
        # Item shipped to an address other than the buyer's home (gift detection).
        "ALTER TABLE amazon_order_items ADD COLUMN shipped_elsewhere BOOLEAN NOT NULL DEFAULT 0",
        # Purchase day (see models.Transaction.purchase_date); NULL is every existing row's value.
        "ALTER TABLE transactions ADD COLUMN purchase_date DATE",
        "ALTER TABLE credit_card_transactions ADD COLUMN purchase_date DATE",
    ]
    with engine.connect() as conn:
        for s in stmts:
            try:
                conn.execute(text(s))
                conn.commit()
            except Exception:
                conn.rollback()  # column already exists — skip

    # is_essential needs a backfill from each item's category, not just a
    # flat default -- unlike every other line above, a plain UPDATE here
    # would re-run (and clobber Dan's manual edits) on every restart, since
    # UPDATE doesn't fail once already applied the way ALTER does. Running
    # the backfill only inside the branch where the ALTER just newly
    # succeeded makes it a true one-time migration.
    #
    # The ALTER and the UPDATE run inside one explicit transaction on a raw
    # DBAPI connection rather than through engine.connect()'s implicit one --
    # pysqlite auto-commits "ALTER TABLE ADD COLUMN" the instant it runs
    # unless it's already inside a transaction, so engine.connect()'s normal
    # commit()/rollback() can only ever undo the UPDATE, never the ALTER: a
    # UPDATE failure (lock contention, etc.) would leave the column
    # permanently stranded with its DEFAULT 1, and the next startup's ALTER
    # would then fail as "duplicate column" -- caught by the same except --
    # so the backfill would never be retried. Issuing "BEGIN" ourselves on
    # the raw connection puts both statements inside one real SQLite
    # transaction, which SQLite's own transactional DDL support can roll
    # back as a unit on any failure, making this safely retryable.
    raw_conn = engine.raw_connection()
    try:
        cur = raw_conn.cursor()
        cur.execute("BEGIN")
        try:
            cur.execute("ALTER TABLE recurring_items ADD COLUMN is_essential BOOLEAN DEFAULT 1")
            cur.execute(
                "UPDATE recurring_items SET is_essential = 0 WHERE category_id IN "
                "(SELECT id FROM categories WHERE is_discretionary = 1)"
            )
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")  # column doesn't exist yet, or backfill already ran -- either way, safe to retry next startup
    finally:
        raw_conn.close()


def migrate_cushions(db, apply: bool) -> list[str]:
    """Fold the retired cushions into the single `users.safety_cushion`.

    For each user with no safety_cushion, take the first non-null, non-zero of
    `wish_settings.cushion`, then the primary checking account's
    `low_balance_threshold`. Returns one log line per change (applied or, with
    apply=False, only reported -- nothing is written). The two old columns stay
    in the schema but are no longer read. Startup runs this with apply=True only
    when CUSHION_MIGRATION_APPLY=1 (see main._lifespan)."""
    from backend import models
    from backend.services.primary_account import primary_checking

    log: list[str] = []
    users = db.query(models.User).filter(models.User.safety_cushion.is_(None)).all()
    for user in users:
        source, value = None, None
        wish = db.query(models.WishSettings).filter(models.WishSettings.user_id == user.id).first()
        if wish is not None and wish.cushion:
            source, value = "wish_settings", wish.cushion
        else:
            acct = primary_checking(db, user.id)
            if acct is not None and acct.low_balance_threshold:
                source, value = "account low_balance_threshold", acct.low_balance_threshold
        if value is None:
            continue
        log.append(f"user {user.id}: safety_cushion <- {value} (from {source})"
                   + ("" if apply else " [dry run]"))
        if apply:
            user.safety_cushion = value
    if apply and log:
        db.commit()
    return log
