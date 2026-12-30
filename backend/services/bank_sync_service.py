"""Orchestrates bank sync across providers (SimpleFIN today, Plaid alongside
it): pulls transactions for every linked account and feeds them through the
existing CSV-import pipeline so dedup, auto-categorization, and rules apply
identically regardless of source."""
from __future__ import annotations
import json
import logging
from dataclasses import dataclass
from decimal import Decimal
from datetime import date, datetime, timedelta, timezone
from sqlalchemy import func
from sqlalchemy.orm import Session
from backend import models, schemas
from backend.services.crypto import decrypt
from backend.services.redact import redact_secrets
from backend.services.metric_history import record_for_users
from backend.services.planned_auto_settle import settle_after_sync
from backend.services.csv_parser import ParsedRow
from backend.services.forecast_engine import AUTO_ANCHOR_NOTE, has_unsettled_projection
from backend.services.import_service import build_preview, run_import
from backend.services.simplefin_client import fetch_transactions
from backend.services.statement_reconcile import reconcile_statement_payment

# Off until the posting-lag case is closed: a manual partial payment
# (record_payment) whose bank copy posts a day or two later is still counted
# toward the REDUCED balance_due and would clear a real unpaid remainder.
# Found in the v2 review, 2026-09-30. The stale-statement warning and the
# one-time reconcile_all_cards catch-up stay available meanwhile.
AUTO_CLEAR_STATEMENTS_IN_SYNC = False

logger = logging.getLogger(__name__)

_INITIAL_LOOKBACK_DAYS = 30  # first sync for a newly-linked account
# Each sync re-fetches from midnight UTC this many days before the last one.
# SimpleFIN stamps a transaction with its transaction date, but it can reach
# the feed days later (a card charge posts 2-3 days after it's made, and the
# Bridge itself refreshes about daily). A 3-day overlap lost those for good:
# 59 card charges and an Oct 13 bill payment between 2026-08-20 and 10-16.
# Re-fetching costs no extra requests, and rows already imported are matched
# by SimpleFIN's id, so the overlap can't duplicate anything.
_OVERLAP_DAYS = 10

_AUTO_ANCHOR_NOTE = AUTO_ANCHOR_NOTE


@dataclass
class PendingCharge:
    """A not-yet-posted charge, provider-agnostic. `amount` uses card
    convention: positive = charge, negative = refund -- the same convention
    CardPendingTransaction.amount and CreditCard.pending_charges already use.
    Each provider's sync caller maps its own transaction shape into this
    before calling replace_pending_snapshot/apply_card_balance, so the shared
    helpers below never need to know which provider a charge came from."""
    external_id: str
    date: date
    amount: Decimal
    merchant: str


def sync_connection(
    db: Session, connection: models.BankConnection, *, cards_only: bool = False,
) -> tuple[int, int]:
    """Sync every linked account for one BankConnection. Isolates failures per
    account so one broken link doesn't block the others, and isolates the
    decrypt step so a corrupted/key-mismatched token can't propagate out to
    the caller (sync_all iterates other connections in the same job).

    Returns (imported, skipped_duplicates) totals across every link on this
    connection -- lets a caller (the "Sync Now" button) tell "ran, found
    nothing new" apart from "ran, here's what changed" instead of the
    timestamp-only signal that used to be the only feedback available.

    cards_only limits the run to credit-card links, skipping bank accounts
    to conserve request quota on a partial sync.

    A Plaid connection goes to plaid_sync_service.sync_plaid_connection, which
    syncs the whole item at once (cards_only doesn't apply). One whose
    sync_cursor is still NULL hasn't had its first import, which only the
    first-import endpoint may run, so it's skipped untouched here. The
    returned pair is then (imported, matched).
    """
    if connection.provider == "plaid":
        if connection.sync_cursor is None:
            return (0, 0)
        # Imported here: plaid_sync_service imports this module's helpers.
        from backend.services.plaid_sync_service import sync_plaid_connection
        try:
            report = sync_plaid_connection(db, connection)
        except Exception:  # noqa: BLE001 -- already logged and recorded on the
            # connection by sync_plaid_connection; sync_all must keep going.
            return (0, 0)
        return (report.imported, report.matched)

    user = db.get(models.User, connection.user_id)
    if not user:
        return (0, 0)

    try:
        access_url = decrypt(connection.access_url_encrypted)
    except Exception as exc:  # noqa: BLE001 -- any decrypt failure isolates this connection only
        logger.error(
            "Bank sync failed to decrypt access token for connection %s: %s",
            connection.id, redact_secrets(str(exc)),
        )
        db.rollback()
        connection.last_error = redact_secrets(str(exc))
        connection.status = models.BankConnectionStatus.error
        connection.last_synced_at = datetime.utcnow()
        db.commit()
        return (0, 0)

    links_q = db.query(models.BankConnectionAccountLink).filter(
        models.BankConnectionAccountLink.connection_id == connection.id,
        models.BankConnectionAccountLink.is_active == True,
    )
    if cards_only:
        links_q = links_q.filter(models.BankConnectionAccountLink.local_credit_card_id.isnot(None))
    links = links_q.all()

    any_success = False
    connection.last_error = None
    total_imported = 0
    total_skipped = 0
    for link in links:
        try:
            imported, skipped = _sync_link(db, user, access_url, link)
            total_imported += imported
            total_skipped += skipped
            any_success = True
        except Exception as exc:  # noqa: BLE001 -- one link's failure (SimpleFinError or
            # anything unexpected out of build_preview/run_import) must never
            # stop the other links on this connection from syncing.
            logger.error(
                "Bank sync failed for connection %s account %s: %s",
                connection.id, link.simplefin_account_id, redact_secrets(str(exc)),
            )
            db.rollback()
            connection.last_error = redact_secrets(str(exc))

    # Any link succeeding brings the connection back to active (last_error is
    # still preserved for visibility even on a partial failure). Only a
    # connection where every link failed flips to `error`.
    if any_success:
        connection.status = models.BankConnectionStatus.active
    elif connection.last_error:
        connection.status = models.BankConnectionStatus.error
    connection.last_synced_at = datetime.utcnow()
    db.commit()
    return (total_imported, total_skipped)


def replace_pending_snapshot(
    db: Session, user: models.User, card: models.CreditCard, pending: list[PendingCharge],
) -> bool:
    """Replace the card's CardPendingTransaction rows with the issuer's
    current pending list and set pending_charges to their total. Returns
    False, touching nothing, for a card whose issuer has never reported
    pending items (no rows before, none now): its pending_charges is
    hand-typed and stays under the older clear-on-import rule. A card that
    had pending rows and now has none really is down to zero."""
    existing = db.query(models.CardPendingTransaction).filter(
        models.CardPendingTransaction.card_id == card.id,
    ).all()
    if not pending and not existing:
        return False
    before = {r.external_id for r in existing}
    for row in existing:
        db.delete(row)
    now = datetime.utcnow()
    for p in pending:
        # PendingCharge.amount already uses card convention (positive=charge).
        db.add(models.CardPendingTransaction(
            user_id=user.id, card_id=card.id, external_id=p.external_id,
            date=p.date, amount=p.amount, merchant=p.merchant,
            synced_at=now,
        ))
    card.pending_charges = max(sum((p.amount for p in pending), Decimal("0")), Decimal("0"))
    card.pending_charges_updated_at = now
    # Measures whether intraday pulls see fresh data (the Bridge refreshes
    # banks roughly daily): if this never logs "changed" on the afternoon
    # run, that run isn't earning its request.
    after = {p.external_id for p in pending}
    logger.info(
        "Pending snapshot for card %s: %s (%d items, %s)",
        card.id, "changed" if after != before else "unchanged", len(pending), card.pending_charges,
    )
    return True


def _fold_late_transactions_into_anchors(db: Session, user_id: int, account_id: int) -> None:
    """Move each automatic anchor by the transactions that arrived after it was
    recorded but are dated on or before its day.

    An auto anchor is the bank's balance at the moment of a sync. A
    transaction dated that day or earlier that only reaches the feed later
    (an Oct 1 insurance charge arrived on Oct 3) wasn't in that
    balance, so the anchor was missing it and the forecast swung up, then
    snapped back down. Hand-entered anchors (no "Auto" note) are the user's
    own figure and are never moved. Bumping updated_at on a moved anchor
    means a later sync can't apply the same transaction twice."""
    anchors = db.query(models.ForecastDayCheckpoint).filter(
        models.ForecastDayCheckpoint.user_id == user_id,
        models.ForecastDayCheckpoint.account_id == account_id,
        models.ForecastDayCheckpoint.note == _AUTO_ANCHOR_NOTE,
    ).all()
    for anchor in anchors:
        late = db.query(func.coalesce(func.sum(models.Transaction.amount), 0)).filter(
            models.Transaction.user_id == user_id,
            models.Transaction.account_id == account_id,
            models.Transaction.is_actual == True,
            models.Transaction.date <= anchor.date,
            models.Transaction.created_at > anchor.updated_at,
        ).scalar()
        if late:
            anchor.actual_balance = Decimal(str(anchor.actual_balance)) + Decimal(str(late))
            anchor.updated_at = datetime.utcnow()


def apply_account_balance(
    db: Session, user: models.User, account: models.Account,
    balance: Decimal, balance_date: datetime | None, imported: int,
) -> None:
    """The account side of a sync: write the fresh balance and, for a
    checking account, anchor the forecast to it. Shared by every provider's
    sync caller -- SimpleFIN today, Plaid alongside it -- so the anchor and
    late-fold logic can't drift between them."""
    if imported:
        db.flush()
        _fold_late_transactions_into_anchors(db, user.id, account.id)
    account.current_balance = balance
    if account.type == models.AccountType.checking:
        # Anchor the forecast to today's real posted balance on every
        # sync, not just once a month via the Monthly Accuracy row's
        # manual "Set actual close" -- forecast_engine.py's day-walk
        # resets its running balance to whatever ForecastDayCheckpoint
        # says for a given date, so a fresh one daily is what keeps
        # drift from compounding for weeks between manual checks.
        # Only checking accounts feed the forecast walk at all, so a
        # checkpoint on a savings/money-market link would be inert.
        # balance_date is the provider's own as-of date for the balance
        # (can lag the sync run by a day); fall back to today only
        # when it's missing.
        checkpoint_date = balance_date.date() if balance_date else date.today()
        # Anything still projected on checkpoint_date -- a paycheck
        # that hasn't cleared, a planned purchase's funding transfer --
        # means the sync ran before that day settled. Checkpointing
        # anyway silently erases that projection from every day after
        # it (see has_unsettled_projection's docstring for the two
        # real incidents this fixes). Skip this sync's checkpoint and
        # let a later one, after the day settles, anchor it instead.
        if not has_unsettled_projection(db, user.id, account.id, checkpoint_date):
            cp = db.query(models.ForecastDayCheckpoint).filter(
                models.ForecastDayCheckpoint.user_id == user.id,
                models.ForecastDayCheckpoint.account_id == account.id,
                models.ForecastDayCheckpoint.date == checkpoint_date,
            ).first()
            if cp:
                cp.actual_balance = balance
                cp.note = _AUTO_ANCHOR_NOTE
            else:
                db.add(models.ForecastDayCheckpoint(
                    user_id=user.id, account_id=account.id,
                    date=checkpoint_date, actual_balance=balance,
                    note=_AUTO_ANCHOR_NOTE,
                ))


def apply_card_balance(
    db: Session, user: models.User, card: models.CreditCard,
    balance_owed: Decimal, balance_date: datetime | None,
    pending: list[PendingCharge], imported: int,
) -> None:
    """The card side of a sync: write the fresh balance owed, replace the
    pending snapshot, and attempt statement reconciliation. `balance_owed` is
    a positive amount owed -- the SimpleFIN caller passes `-balance` since
    SimpleFIN reports a card's liability as a negative balance; Plaid already
    reports it positive. Shared by every provider's sync caller."""
    # A card issuer's own balance feed can lag real-world posting by
    # days -- a payment leaves checking (and gets picked up there)
    # long before the card issuer's own balance reflects it. When
    # import_service.py's payoff detection already confirmed newer,
    # dated debt-paid evidence from the checking side (balance_as_of),
    # a card-side sync with an OLDER or absent balance-date is not
    # allowed to regress that -- it would silently resurrect debt
    # checking already proved was paid. No signal on either side
    # (both None) keeps the pre-existing behavior: always trust it.
    # Confirmed live 2026-09-01: Chase Sapphire's own feed was still
    # reporting a pre-payment balance six days after the payment.
    stale = (
        balance_date is not None
        and card.balance_as_of is not None
        and balance_date < card.balance_as_of
    )
    if not stale:
        # CreditCard.current_balance is a positive amount owed everywhere
        # else in this codebase (import_service subtracts signed amounts,
        # utilization_pct divides by credit_limit); balance_owed already
        # uses that convention.
        card.current_balance = balance_owed
        if balance_date is not None:
            card.balance_as_of = balance_date

    # payment_sent_pending_sync no longer clears here: it now clears when
    # the payment itself posts to checking -- see import_service.py's
    # run_import CC-payoff detection.

    if not replace_pending_snapshot(db, user, card, pending) and (
        card.pending_charges and card.pending_charges > 0 and imported > 0
    ):
        # No pending feed for this card (some issuers never send one).
        # the user's call (final whole-branch review, 2026-08-28): only
        # clear when this sync actually brought in new transactions
        # for this card -- a balance refresh alone isn't proof the
        # hand-typed figure is stale, but real posted activity is.
        # A no-op sync (current_balance unchanged, nothing new
        # imported) now leaves the pending figure alone, so it keeps
        # feeding the forecast's second hop and budget_snapshot's
        # Left to Spend until something real actually supersedes it.
        card.pending_charges = Decimal("0")
        card.pending_charges_updated_at = None

    try:
        # Proves full payment from this card's own transaction
        # history (payments/refunds import as negative amounts) and
        # clears a stale balance_due the moment it's provable --
        # see statement_reconcile.py. Never allowed to fail the
        # sync it rides along with: a reconcile bug must not take
        # down the transaction import it has nothing to do with.
        #
        # begin_nested() makes it a SAVEPOINT: a DB-level failure
        # (e.g. a failed flush) rolls back only the reconcile's own
        # writes. Without it, a failed flush leaves the whole
        # session needing a rollback, and the commit below would
        # throw away this sync's current_balance/last_synced_at too.
        if AUTO_CLEAR_STATEMENTS_IN_SYNC:
            with db.begin_nested():
                reconcile_statement_payment(db, card, date.today())
    except Exception as exc:  # noqa: BLE001 -- isolate this card's reconcile
        # attempt from the sync it rides along with.
        logger.error(
            "Statement reconcile failed for card %s: %s", card.id, exc,
        )


def _sync_link(
    db: Session, user: models.User, access_url: str, link: models.BankConnectionAccountLink,
) -> tuple[int, int]:
    # last_synced_at is stored UTC-naive; it must be tagged UTC before it
    # becomes a timestamp, or .timestamp() reads it as local time.
    last = link.last_synced_at or (datetime.utcnow() - timedelta(days=_INITIAL_LOOKBACK_DAYS - _OVERLAP_DAYS))
    since_day = (last - timedelta(days=_OVERLAP_DAYS)).date()
    since = datetime(since_day.year, since_day.month, since_day.day, tzinfo=timezone.utc)
    is_card = link.local_credit_card_id is not None
    fetched, balance, balance_date = fetch_transactions(
        access_url, link.simplefin_account_id, since, include_pending=is_card,
    )
    # Pending card charges only ever feed CreditCard.pending_charges below;
    # importing them would duplicate each one once its posted copy arrives
    # (usually under a new id).
    pending = [t for t in fetched if t.pending]
    txns = [t for t in fetched if not t.pending]
    # SimpleFIN charges are negative; PendingCharge uses card convention
    # (positive=charge), same as replace_pending_snapshot's caller contract.
    pending_charges = [
        PendingCharge(external_id=t.id, date=t.posted.date(), amount=-t.amount, merchant=t.description[:256])
        for t in pending
    ]

    if user.debug_capture_raw_bank_data and txns:
        _capture_raw_snapshots(db, user.id, txns)

    parsed_rows = [
        ParsedRow(
            date=t.posted.date(), description=t.description, amount=t.amount,
            external_id=t.id,
            purchase_date=t.transacted.date() if t.transacted else None,
        )
        for t in txns
    ]

    imported = 0
    skipped = 0
    if parsed_rows:
        preview_rows = build_preview(db, user, parsed_rows, card_id=link.local_credit_card_id)
        # build_preview stamps each preview row with the index of the ParsedRow
        # it came from, so we recover SimpleFIN's transaction id by index rather
        # than widening the preview/confirm contract for every CSV caller.
        confirm_rows = [
            schemas.ImportConfirmRow(
                date=r.date, description=r.description, amount=r.amount,
                category_id=r.category_id, is_transfer=r.is_transfer,
                recurring_item_id=r.suggested_recurring_item_id,
                external_id=parsed_rows[r.row_index].external_id,
                purchase_date=parsed_rows[r.row_index].purchase_date,
            )
            for r in preview_rows
        ]
        result = run_import(
            db, user, confirm_rows,
            account_id=link.local_account_id,
            card_id=link.local_credit_card_id,
            source=models.TransactionSource.bank_sync,
            card_source=models.CardTransactionSource.bank_sync,
        )
        imported = result.imported
        skipped = result.skipped_duplicates

    if link.local_account_id:
        account = db.get(models.Account, link.local_account_id)
        if account:
            apply_account_balance(db, user, account, balance, balance_date, imported)
    elif link.local_credit_card_id:
        card = db.get(models.CreditCard, link.local_credit_card_id)
        if card:
            # SimpleFIN reports a card's liability as a NEGATIVE balance;
            # apply_card_balance wants a positive amount owed. Flip the sign.
            apply_card_balance(db, user, card, -balance, balance_date, pending_charges, imported)

    link.last_synced_at = datetime.utcnow()
    db.commit()
    return (imported, skipped)


def _capture_raw_snapshots(db: Session, user_id: int, txns: list) -> None:
    """Debug-only: overwrite this user's raw snapshot for each external_id so
    a re-synced overlap window updates the capture in place instead of
    accumulating duplicate rows for the same transaction (_OVERLAP_DAYS
    re-fetches the last few days on every sync)."""
    existing = {
        s.external_id: s
        for s in db.query(models.BankSyncRawSnapshot).filter(
            models.BankSyncRawSnapshot.user_id == user_id,
            models.BankSyncRawSnapshot.external_id.in_([t.id for t in txns]),
        ).all()
    }
    for t in txns:
        raw_json = json.dumps(t.raw, default=str)
        if t.id in existing:
            existing[t.id].raw_json = raw_json
            existing[t.id].captured_at = datetime.utcnow()
        else:
            db.add(models.BankSyncRawSnapshot(
                user_id=user_id, external_id=t.id, raw_json=raw_json,
            ))


def sync_all(db: Session, *, cards_only: bool = False, providers: set[str] | None = None) -> None:
    """Entry point for the daily scheduled job -- syncs every connection the
    user hasn't explicitly disconnected. Errored connections are deliberately
    INCLUDED: sync_connection is the only code path that can flip status back
    to `active`, so excluding `error` would make a single transient failure
    (timeout, bank unreachable) permanent. Isolates each connection so one
    connection's unexpected failure (including a decrypt error or anything
    sync_connection itself doesn't catch) can never abort the rest of the job.

    `providers`, when given, limits the run to connections whose `provider`
    is in the set (e.g. the Plaid-only four-times-a-day schedule next to a
    SimpleFIN-only once-a-day one). None (the default) syncs every provider.
    Inactive links are filtered separately, inside sync_connection's own
    query -- that's a per-link decision, not a per-connection one."""
    connections_q = db.query(models.BankConnection).filter(
        models.BankConnection.status != models.BankConnectionStatus.disconnected,
    )
    if providers is not None:
        connections_q = connections_q.filter(models.BankConnection.provider.in_(providers))
    connections = connections_q.all()
    for connection in connections:
        try:
            sync_connection(db, connection, cards_only=cards_only)
        except Exception as exc:  # noqa: BLE001 -- defense in depth: sync_connection
            # already isolates decrypt and per-link failures internally, but
            # nothing raised while processing one connection may prevent
            # sync_all from attempting every other connection.
            logger.error(
                "Bank sync job failed entirely for connection %s: %s",
                connection.id, redact_secrets(str(exc)),
            )
            db.rollback()
    # Once every provider is done, so a user with both a SimpleFIN and a
    # Plaid connection is matched against the full picture exactly once.
    user_ids = [c.user_id for c in connections]
    settle_after_sync(db, user_ids)
    record_for_users(db, user_ids, "sync")
