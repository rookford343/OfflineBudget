"""Shared import logic used by both the HTTP router and CLI."""
from __future__ import annotations
import logging
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from sqlalchemy import func, or_
from sqlalchemy.orm import Session
from backend import models, schemas
from backend.services.csv_parser import ParsedRow
from backend.services.auto_categorizer import categorize
from backend.services.card_matching import card_matches_description
from backend.services.statement_reconcile import _FULL_COVERAGE_SLOP
from backend.services.redact import redact_secrets
from backend.services.transfer_verification import verify_scheduled_transfers

logger = logging.getLogger(__name__)

# ACH/bank noise suffixes to strip before matching
_ACH_NOISE = re.compile(
    r"\s+(ppd|ccd|web|tel|ctx)\s+id[:\s]*\S*$"
    r"|\s+id[:\s]*\d{6,}$"
    r"|\s+(ach|autopay|online\s+payment|direct\s+dep(osit)?)$",
    re.IGNORECASE,
)

_STOP_WORDS = {"the", "ppd", "id", "ind", "crd", "inc", "llc", "co", "a", "an"}

# Synonym collapse: normalize these to a common token before scoring
_SYNONYMS: dict[str, str] = {
    "payroll": "paycheck",
    "salary": "paycheck",
    "wages": "paycheck",
    "direct": "paycheck",
    "dep": "paycheck",
    "deposit": "paycheck",
    "autopay": "payment",
    "auto": "payment",
    "pay": "payment",
}


def _normalize_for_match(text: str) -> set[str]:
    """Return a set of normalized tokens for fuzzy name matching."""
    text = _ACH_NOISE.sub("", text)
    tokens = re.sub(r"[^a-z0-9\s]", " ", text.lower()).split()
    result: set[str] = set()
    for t in tokens:
        if t in _STOP_WORDS or len(t) < 2:
            continue
        result.add(_SYNONYMS.get(t, t))
    return result


# Words too common to be evidence: "pay"/"autopay" normalize to "payment",
# which every Zelle transfer and every "... Payment" bill share.
_GENERIC_MATCH_TOKENS = {"payment"}
# A bill can be paid days after its due date (autopay on the 13th for a bill
# due the 8th), so the date window is wider than the old +/-3 days; name
# evidence is now required, which is what keeps a wider window safe.
_MATCH_WINDOW_DAYS = 7
_AMOUNT_RATIO = (Decimal("0.85"), Decimal("1.15"))


def _shared_name_tokens(txn_desc: str, item_name: str) -> list[str]:
    """The meaningful description words shared with the bill name.

    Generic words don't count, and a word of 4+ letters that starts the other
    counts as shared, so "DUKEENERGY" is evidence for "Duke Electric"."""
    desc = _normalize_for_match(txn_desc) - _GENERIC_MATCH_TOKENS
    name = _normalize_for_match(item_name) - _GENERIC_MATCH_TOKENS
    return [
        t for t in desc
        if any(t == u or (min(len(t), len(u)) >= 4 and (t.startswith(u) or u.startswith(t))) for u in name)
    ]


def _name_score(txn_desc: str, item_name: str) -> int:
    """How many meaningful words the description and the bill name share."""
    return len(_shared_name_tokens(txn_desc, item_name))


def _evidence_tokens(text: str) -> set[str]:
    """Meaningful words of a description: no generic words, and nothing with a
    digit (masked account numbers and reference ids change every time)."""
    return {
        t for t in _normalize_for_match(text) - _GENERIC_MATCH_TOKENS
        if not any(ch.isdigit() for ch in t) and "xxx" not in t
    }


def _best_recurring_match(
    candidates: list[models.RecurringItem],
    description: str,
    amount: Decimal,
    on,
    confirmed_amounts: dict[int, list[Decimal]],
    payee_history: dict[int, set[str]],
) -> models.RecurringItem | None:
    """The one place an imported checking transaction is matched to a bill.

    A link marks the bill paid in the forecast, so no link beats a wrong one.
    A candidate must pass all of:
      - it isn't charged to a card (card-paid bills never hit checking);
      - a card-payment debit only matches a card-payment item, and nothing
        else does;
      - it actually fires (frequency, month, start/end) within 3 days of the
        transaction, or 7 when the name matches -- except a monthly item
        flagged `is_floating`, which only has to fire somewhere in the
        transaction's calendar month (no date varies, so there's no "near"
        to require);
      - the amount is within 15% of the planned or a confirmed bill amount;
      - there is evidence it is this payee: a shared meaningful word in the
        name, or an earlier payment from this payee already linked to it.
    Without the evidence rule, any same-sized debit near a due date was
    linked (a Zelle transfer to a gas bill, a Duke payment to a doctor's)."""
    from backend.services.card_matching import looks_like_card_autopay
    from backend.services.forecast_engine import _fires_on

    is_card_payment = amount < 0 and looks_like_card_autopay(description)
    amount = abs(amount)
    lo, hi = _AMOUNT_RATIO
    words = _evidence_tokens(description)
    best, best_key = None, (0, 0)
    for item in candidates:
        if item.card_id is not None or item.amount <= 0:
            continue
        if (item.type == models.RecurringType.credit_card_payment) != is_card_payment:
            continue
        name_hits = _name_score(description, item.name)
        history_hits = len(words & payee_history.get(item.id, set()))
        if not (name_hits or history_hits):
            continue
        if item.is_floating and item.frequency == models.RecurringFrequency.monthly:
            # No fixed date to be "near" -- a floating item only has to fire
            # somewhere in the transaction's calendar month. _fires_in_month
            # (shared with card_recurring_match.py and
            # recurring_floating_status.py) loops _fires_on over every day
            # of that month rather than a +/-window check, so the floating
            # path stays under the exact same is_active/start_date/end_date
            # gate every other candidate is subject to. Scoped to monthly
            # per the floating-expenses design doc; other frequencies fall
            # through to the window check below.
            from backend.services.recurring_schedule import _fires_in_month
            if not _fires_in_month(item, on.year, on.month):
                continue
        else:
            window = _MATCH_WINDOW_DAYS if name_hits else 3
            if not any(_fires_on(item, on + timedelta(days=k)) for k in range(-window, window + 1)):
                continue
        targets = [item.amount, *confirmed_amounts.get(item.id, [])]
        if not any(t > 0 and lo <= amount / t <= hi for t in targets):
            continue
        key = (name_hits, history_hits)
        if key > best_key:
            best, best_key = item, key
    return best


def _payee_history(db: Session, user_id: int) -> dict[int, set[str]]:
    """Each bill's payee words, learned from transactions already linked to
    it -- checking Transaction.description, and CreditCardTransaction.merchant
    for a card-linked item. Before the card half was added here, a card-linked
    floating item's history_hits was always 0: this query only ever looked at
    checking rows, so a card item never got credit for its own past matches
    the way a checking item already did -- same blind-spot shape as the
    checking-only matcher bug this plan's Task 2 fixed."""
    out: dict[int, set[str]] = {}
    rows = db.query(models.Transaction.recurring_item_id, models.Transaction.description).filter(
        models.Transaction.user_id == user_id, models.Transaction.recurring_item_id.isnot(None),
    )
    for item_id, desc in rows:
        out.setdefault(item_id, set()).update(_evidence_tokens(desc))
    card_rows = db.query(
        models.CreditCardTransaction.recurring_item_id, models.CreditCardTransaction.merchant,
    ).filter(
        models.CreditCardTransaction.user_id == user_id,
        models.CreditCardTransaction.recurring_item_id.isnot(None),
    )
    for item_id, merchant in card_rows:
        out.setdefault(item_id, set()).update(_evidence_tokens(merchant))
    return out


def _confirmed_bill_amounts(db: Session, user_id: int) -> dict[int, list[Decimal]]:
    out: dict[int, list[Decimal]] = {}
    for o in db.query(models.BillAmountOverride).filter(models.BillAmountOverride.user_id == user_id):
        out.setdefault(o.recurring_item_id, []).append(Decimal(str(o.actual_amount)))
    return out


def _try_auto_match(txn: models.Transaction, db: Session) -> None:
    """Link txn to a recurring item on the same account, in the matching
    direction (income for credits, everything else for debits)."""
    recurring = db.query(models.RecurringItem).filter(
        models.RecurringItem.user_id == txn.user_id,
        models.RecurringItem.account_id == txn.account_id,
        models.RecurringItem.is_active == True,
    ).all()
    is_credit = txn.amount > 0
    candidates = [r for r in recurring if (r.type == models.RecurringType.income) == is_credit]
    best = _best_recurring_match(candidates, txn.description, txn.amount, txn.date,
                                 _confirmed_bill_amounts(db, txn.user_id), _payee_history(db, txn.user_id))
    if best is not None:
        txn.recurring_item_id = best.id


def _try_auto_match_card(ct: models.CreditCardTransaction, db: Session) -> None:
    """Card-side twin of _try_auto_match: link ct to a floating recurring
    expense charged to the same card. best_card_recurring_match itself
    enforces is_floating/amount>0 on the CANDIDATE recurring items, so this
    candidate pool only needs to be narrowed to the card -- but ct itself
    must also be a real charge, not a refund/credit.

    CreditCardTransaction.amount is positive=charge, negative=refund/credit
    (see run_import's ct= construction above for the sign-flip rationale).
    best_card_recurring_match takes abs(amount) before comparing, with no
    sign check of its own -- it also serves build_preview's card branch,
    which passes ParsedRow.amount (the opposite convention: negative=charge)
    and only ever calls it when that row is already a charge. Without this
    guard here, a $45.00 refund landed as ct.amount=-45.00, got abs()'d to
    45.00, and matched the Haircut item as if it were that month's charge --
    reproduced live: a refund auto-linked as the month's match."""
    if ct.amount <= 0:
        return
    from backend.services.card_recurring_match import best_card_recurring_match

    recurring = db.query(models.RecurringItem).filter(
        models.RecurringItem.user_id == ct.user_id,
        models.RecurringItem.card_id == ct.card_id,
        models.RecurringItem.is_active == True,
    ).all()
    best = best_card_recurring_match(recurring, ct.merchant, ct.amount, ct.date,
                                     _confirmed_bill_amounts(db, ct.user_id), _payee_history(db, ct.user_id))
    if best is not None:
        ct.recurring_item_id = best.id


def build_preview(
    db: Session,
    user: models.User,
    parsed_rows: list[ParsedRow],
    skip_categorization: bool = False,
    card_id: int | None = None,
) -> list[schemas.ImportPreviewRow]:
    """Categorize parsed rows using transaction history and keyword rules."""
    if skip_categorization:
        return [
            schemas.ImportPreviewRow(
                row_index=i,
                date=row.date,
                description=row.description,
                amount=row.amount,
                category_id=None,
                category_name=None,
                needs_review=False,
                is_transfer=row.is_transfer,
            )
            for i, row in enumerate(parsed_rows)
        ]

    all_cats = db.query(models.Category).filter(
        models.Category.user_id == user.id,
    ).all()

    history_map: dict[str, int] = {}
    checking_hist = (
        db.query(models.Transaction.description, models.Transaction.category_id, func.count().label("cnt"))
        .filter(models.Transaction.user_id == user.id, models.Transaction.category_id.isnot(None))
        .group_by(models.Transaction.description, models.Transaction.category_id)
        .order_by(func.count().desc())
        .all()
    )
    for desc, cat_id, _ in checking_hist:
        key = desc.lower()
        if key not in history_map:
            history_map[key] = cat_id

    card_hist = (
        db.query(models.CreditCardTransaction.merchant, models.CreditCardTransaction.category_id, func.count().label("cnt"))
        .filter(models.CreditCardTransaction.user_id == user.id, models.CreditCardTransaction.category_id.isnot(None))
        .group_by(models.CreditCardTransaction.merchant, models.CreditCardTransaction.category_id)
        .order_by(func.count().desc())
        .all()
    )
    for merchant, cat_id, _ in card_hist:
        key = merchant.lower()
        if key not in history_map:
            history_map[key] = cat_id

    from backend.services.rules_engine import apply_rules
    cat_by_id = {c.id: c for c in all_cats}
    user_rules = (
        db.query(models.TransactionRule)
        .filter(models.TransactionRule.user_id == user.id, models.TransactionRule.is_active == True)
        .order_by(models.TransactionRule.priority.desc())
        .all()
    )

    # Pre-load all active recurring items for this user once
    all_recurring = db.query(models.RecurringItem).filter(
        models.RecurringItem.user_id == user.id,
        models.RecurringItem.is_active == True,
    ).all()
    if card_id is not None:
        # Card-side matching only ever considers items charged to this card;
        # best_card_recurring_match itself narrows further to is_floating
        # and amount > 0, so this pool doesn't need to pre-filter those.
        from backend.services.card_recurring_match import best_card_recurring_match
        card_recurring = [r for r in all_recurring if r.card_id == card_id]
    else:
        expense_recurring = [r for r in all_recurring if r.type == models.RecurringType.expense]
        income_recurring = [r for r in all_recurring if r.type == models.RecurringType.income]
        cc_payment_recurring = [r for r in all_recurring if r.type == models.RecurringType.credit_card_payment]

    confirmed_amounts = _confirmed_bill_amounts(db, user.id)
    payee_history = _payee_history(db, user.id)

    def _best_suggestion(
        candidates: list[models.RecurringItem], row: ParsedRow,
    ) -> tuple[int | None, str | None]:
        best = _best_recurring_match(candidates, row.description, row.amount, row.date,
                                     confirmed_amounts, payee_history)
        return (best.id, best.name) if best else (None, None)

    preview_rows: list[schemas.ImportPreviewRow] = []
    for i, row in enumerate(parsed_rows):
        matched_cat = categorize(row.description, all_cats, history_map)
        is_transfer = row.is_transfer

        if matched_cat is None and user_rules:
            rule_match = apply_rules(row.description, user_rules)
            if rule_match:
                if rule_match.is_transfer:
                    is_transfer = True
                elif rule_match.category_id and rule_match.category_id in cat_by_id:
                    matched_cat = cat_by_id[rule_match.category_id]

        suggested_item_id = None
        suggested_item_name = None

        if card_id is not None:
            # Card rows follow SimpleFIN/ParsedRow convention: negative is a
            # charge, positive a return/credit -- only a charge can match a
            # recurring expense.
            if row.amount < 0:
                best = best_card_recurring_match(card_recurring, row.description, row.amount, row.date,
                                                 confirmed_amounts, payee_history)
                if best is not None:
                    suggested_item_id, suggested_item_name = best.id, best.name
        elif row.amount < 0:
            # The matcher itself routes card-payment debits to card-payment
            # items and everything else to expenses.
            suggested_item_id, suggested_item_name = _best_suggestion(expense_recurring + cc_payment_recurring, row)
        elif row.amount > 0:
            # Credit (income)
            suggested_item_id, suggested_item_name = _best_suggestion(income_recurring, row)

        preview_rows.append(schemas.ImportPreviewRow(
            row_index=i,
            date=row.date,
            description=row.description,
            amount=row.amount,
            category_id=matched_cat.id if matched_cat else None,
            category_name=matched_cat.name if matched_cat else None,
            needs_review=matched_cat is None and not is_transfer,
            is_transfer=is_transfer,
            suggested_recurring_item_id=suggested_item_id,
            suggested_recurring_item_name=suggested_item_name,
        ))
    return preview_rows


_WHITESPACE_RE = re.compile(r"\s+")


def _normalize_desc(desc: str) -> str:
    """Collapse internal whitespace before comparing descriptions across
    import sources. A bank's CSV export commonly pads ACH descriptions to a
    fixed column width ("PAYROLL     PPD ID: 123"); SimpleFIN returns the
    same real transaction already whitespace-normalized ("PAYROLL PPD ID:
    123"). Both describe the identical event, but a plain equality check
    never matches them -- confirmed live 2026-08-08: 17 checking transactions
    ($33k) were silently double-imported on a first sync because of exactly
    this mismatch."""
    return _WHITESPACE_RE.sub(" ", desc.strip())


_DATE_WINDOW_DAYS = 3


def _pick_closest(candidates: list, row_date: date, text_of, normalized: str, consumed: set[int]):
    """Choose the single best duplicate among heuristic candidates.

    Requires the whitespace-normalized description to match, then prefers the
    candidate whose date is closest to the incoming row (ties broken by id, so
    the choice is deterministic). `consumed` holds the ids already claimed by
    earlier rows in the same import batch, keeping matching strictly 1:1 --
    without it a genuine repeat charge would match the same stored row as its
    predecessor and be silently dropped.
    """
    matches = [
        c for c in candidates
        if c.id not in consumed and _normalize_desc(text_of(c)) == normalized
    ]
    if not matches:
        return None
    return min(matches, key=lambda c: (abs((c.date - row_date).days), c.id))


def _find_duplicate_transaction(
    db: Session, user_id: int, account_id: int, row: schemas.ImportConfirmRow,
    consumed: set[int] | None = None,
) -> models.Transaction | None:
    """Duplicate lookup for a checking-account import row.

    Rows that carry the provider's own transaction id (bank sync) match on that
    id, because the legacy (date, amount, description) heuristic silently
    collapses two genuinely distinct same-day charges -- two identical $5.00
    coffees -- into one. When the id doesn't match anything, we still fall back
    to the heuristic but restricted to rows that predate this column
    (external_id IS NULL), so upgrading an existing database doesn't re-import
    already-synced history. Rows without an external_id (CSV, OFX, manual) use
    the heuristic against everything. Description comparison is whitespace-
    normalized in Python (not at the DB level) -- see _normalize_desc.

    The heuristic matches within +/-_DATE_WINDOW_DAYS rather than on an exact
    date. A bank or card CSV export carries the transaction date while
    SimpleFIN reports the *post* date, routinely 1-2 days later, so exact-date
    matching let sync re-import history a CSV had already loaded -- confirmed
    live 2026-08-12: 118 card transactions ($6,000.00) were double-counted
    across 2026-07-10..2026-08-04 this way, inflating the Household Snapshot's
    category totals and the weekly email. Matching is 1:1 via `consumed`, so
    widening the window cannot swallow a genuine repeat charge.
    """
    consumed = consumed if consumed is not None else set()
    lo = row.date - timedelta(days=_DATE_WINDOW_DAYS)
    hi = row.date + timedelta(days=_DATE_WINDOW_DAYS)
    base = db.query(models.Transaction).filter(
        models.Transaction.user_id == user_id,
        models.Transaction.account_id == account_id,
        models.Transaction.date.between(lo, hi),
        models.Transaction.amount == row.amount,
    )
    normalized = _normalize_desc(row.description)
    if row.external_id:
        by_id = db.query(models.Transaction).filter(
            models.Transaction.user_id == user_id,
            models.Transaction.account_id == account_id,
            or_(
                models.Transaction.external_id == row.external_id,
                models.Transaction.alt_external_id == row.external_id,
            ),
        ).first()
        if by_id:
            return by_id
        candidates = base.filter(models.Transaction.external_id.is_(None)).all()
    else:
        candidates = base.all()
    return _pick_closest(candidates, row.date, lambda c: c.description, normalized, consumed)


def _find_duplicate_card_transaction(
    db: Session, user_id: int, card_id: int, row: schemas.ImportConfirmRow,
    consumed: set[int] | None = None,
) -> models.CreditCardTransaction | None:
    """Card-side twin of _find_duplicate_transaction -- same rationale, and the
    side where the exact-date window actually bit (all 130 live duplicates were
    card rows; checking was clean).

    Compares against -row.amount, not abs(row.amount) -- see run_import's
    CreditCardTransaction creation for why the sign flips on the way in.
    """
    consumed = consumed if consumed is not None else set()
    lo = row.date - timedelta(days=_DATE_WINDOW_DAYS)
    hi = row.date + timedelta(days=_DATE_WINDOW_DAYS)
    base = db.query(models.CreditCardTransaction).filter(
        models.CreditCardTransaction.user_id == user_id,
        models.CreditCardTransaction.card_id == card_id,
        models.CreditCardTransaction.date.between(lo, hi),
        models.CreditCardTransaction.amount == -row.amount,
    )
    normalized = _normalize_desc(row.description)
    if row.external_id:
        by_id = db.query(models.CreditCardTransaction).filter(
            models.CreditCardTransaction.user_id == user_id,
            models.CreditCardTransaction.card_id == card_id,
            or_(
                models.CreditCardTransaction.external_id == row.external_id,
                models.CreditCardTransaction.alt_external_id == row.external_id,
            ),
        ).first()
        if by_id:
            return by_id
        candidates = base.filter(models.CreditCardTransaction.external_id.is_(None)).all()
    else:
        candidates = base.all()
    return _pick_closest(candidates, row.date, lambda c: c.merchant, normalized, consumed)


def _bank_linked(db: Session, user_id: int, account_id: int | None) -> bool:
    """True when a bank connection owns this account's balance."""
    if account_id is None:
        return False
    return db.query(models.BankConnectionAccountLink).join(
        models.BankConnection,
        models.BankConnection.id == models.BankConnectionAccountLink.connection_id,
    ).filter(
        models.BankConnection.user_id == user_id,
        models.BankConnectionAccountLink.local_account_id == account_id,
    ).first() is not None


def run_import(
    db: Session,
    user: models.User,
    rows: list[schemas.ImportConfirmRow],
    account_id: int | None,
    card_id: int | None,
    source: models.TransactionSource = models.TransactionSource.csv_import,
    card_source: models.CardTransactionSource = models.CardTransactionSource.csv_import,
    consumed: set[int] | None = None,
) -> schemas.ImportConfirmResponse:
    """Insert transactions, update balances, and skip duplicates.

    `consumed` optionally seeds the set of stored row ids the heuristic dedup
    may not pick (the Plaid sync passes the rows its cutover matcher already
    claimed). It is copied, never mutated."""
    imported = 0
    skipped = 0
    now = datetime.utcnow()
    # Ids already claimed as a duplicate by an earlier row in this batch, so
    # two incoming rows can never both dedupe against the same stored one --
    # see _pick_closest.
    consumed = set(consumed) if consumed else set()
    # External ids already inserted earlier in THIS batch. The dedup queries
    # below only see committed/flushed rows, and this session runs with
    # autoflush=False (database.py) -- so when SimpleFIN hands back the same
    # transaction twice in one sync call (real incident, 2026-09-12: a
    # merchant charge landed as two separate CreditCardTransaction rows), the
    # second row's query doesn't see the first row's still-unflushed insert
    # and both get created. Cross-sync duplicates (a later call, after the
    # first has committed) were already caught by the DB query; this closes
    # the within-batch gap.
    seen_external_ids: set[str] = set()

    for row in rows:
        if row.external_id and row.external_id in seen_external_ids:
            skipped += 1
            continue
        if account_id:
            dup = _find_duplicate_transaction(db, user.id, account_id, row, consumed)
            if dup:
                consumed.add(dup.id)
                skipped += 1
                continue

            txn = models.Transaction(
                user_id=user.id,
                account_id=account_id,
                category_id=row.category_id,
                date=row.date,
                amount=row.amount,
                description=row.description,
                notes=row.notes,
                recurring_item_id=row.recurring_item_id,
                is_actual=True,
                source=source,
                external_id=row.external_id,
                purchase_date=row.purchase_date,
                imported_at=now,
            )
            if not row.recurring_item_id:
                _try_auto_match(txn, db)
            db.add(txn)

            account = db.get(models.Account, account_id)
            if account and account.user_id == user.id and not _bank_linked(db, user.id, account_id):
                # Only for accounts the app tracks by arithmetic. On a
                # bank-linked account the synced balance is already current and
                # authoritative, so adding imported history to it double-counts
                # every row -- backfilling two years of statements inflated a
                # savings balance far above the real one, silently, because the
                # rows themselves were correct.
                account.current_balance += row.amount

            # CC payoff detection: reduce matched card's balance. Fires on a
            # manually-tagged transfer OR any bank_sync-sourced row -- a real
            # bank's autopay/payment description ("CHASE CREDIT CRD AUTOPAY")
            # is deterministic, machine-generated text, so requiring the user to
            # hand-tag a transaction_rule as is_transfer for every card before
            # this ever fires was the actual bug: no such rule existed, so a
            # card's current_balance sat stale until its OWN (slower) bank
            # sync eventually caught up -- days during which the forecast
            # planned to pay off debt that checking had already paid off.
            # Confirmed live 2026-09-01: Chase Sapphire sat at $5,000.00 six
            # days after a $7,000.00 autopay because is_transfer stayed False.
            if row.is_transfer or source == models.TransactionSource.bank_sync:
                for card in db.query(models.CreditCard).filter_by(user_id=user.id).all():
                    if card_matches_description(card, row.description):
                        card.current_balance = max(
                            Decimal("0"),
                            Decimal(str(card.current_balance)) - abs(Decimal(str(row.amount)))
                        )
                        # A real, dated fact ("this much debt was confirmed
                        # paid as of row.date") outranks a same-or-later sync
                        # of the card's OWN feed if that feed is still
                        # reporting a balance from before this date -- see
                        # bank_sync_service.py's staleness guard.
                        as_of = datetime.combine(row.date, datetime.min.time())
                        if card.balance_as_of is None or as_of > card.balance_as_of:
                            card.balance_as_of = as_of

                        # payment_sent_pending_sync clears here, the moment
                        # the payment's own debit posts to checking -- not
                        # on every card-balance sync (bank_sync_service.py's
                        # apply_card_balance no longer touches it). Plaid's
                        # 4x/day cadence cleared the old marker within hours,
                        # long before the payment actually posted, so the
                        # forecast stopped subtracting it while checking
                        # still hadn't caught up. A credit (positive amount)
                        # is a refund/return, not a payment leaving checking,
                        # so it never touches the marker -- only a debit does.
                        if row.amount < 0 and card.payment_sent_pending_sync:
                            remaining = (
                                Decimal(str(card.payment_sent_amount or 0))
                                - abs(Decimal(str(row.amount)))
                            )
                            if remaining <= _FULL_COVERAGE_SLOP:
                                card.payment_sent_pending_sync = False
                                card.payment_sent_amount = None
                            else:
                                # Partial/split payment: keep the flag set
                                # and carry the unmatched remainder forward
                                # so a later debit can finish clearing it.
                                card.payment_sent_amount = remaining
                        break

            if row.external_id:
                seen_external_ids.add(row.external_id)
            imported += 1

        elif card_id:
            dup = _find_duplicate_card_transaction(db, user.id, card_id, row, consumed)
            if dup:
                consumed.add(dup.id)
                skipped += 1
                continue

            ct = models.CreditCardTransaction(
                card_id=card_id,
                user_id=user.id,
                category_id=row.category_id,
                date=row.date,
                # row.amount follows SimpleFIN/ParsedRow convention (negative
                # = a sale/charge, positive = a return/credit -- same as
                # checking). CreditCardTransaction.amount is the opposite
                # (positive = charge, negative = refund/credit), so this is
                # a sign flip, not abs(). abs() silently discarded every
                # refund's sign, storing it as an indistinguishable extra
                # charge -- confirmed against real Chase data (a $25 refund
                # showed as a $25 charge, inflating that week's spend by
                # $25 with nothing to net it against).
                amount=-row.amount,
                merchant=row.description,
                source=card_source,
                external_id=row.external_id,
                purchase_date=row.purchase_date,
                recurring_item_id=row.recurring_item_id,
            )
            if not row.recurring_item_id:
                _try_auto_match_card(ct, db)
            db.add(ct)

            card = db.get(models.CreditCard, card_id)
            if card and card.user_id == user.id:
                # Sales are negative (increase what's owed), returns/credits are
                # positive (decrease it) -- subtracting the signed amount handles both.
                card.current_balance -= row.amount

            if row.external_id:
                seen_external_ids.add(row.external_id)
            imported += 1

    db.commit()
    # A file import can bring in the real transfer a scheduled plan is waiting
    # for; verify now so the two don't double-count until the next bank sync.
    try:
        verify_scheduled_transfers(db, user.id)
    except Exception as exc:  # noqa: BLE001 -- best-effort after a committed import
        logger.error("Planned-transfer verification failed after import for user %s: %s",
                     user.id, redact_secrets(str(exc)))
        db.rollback()
    return schemas.ImportConfirmResponse(imported=imported, skipped_duplicates=skipped)
