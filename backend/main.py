import logging
import os
from contextlib import asynccontextmanager
from datetime import date

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.config import settings
from backend.database import create_tables, upgrade_schema, upgrade_categories, migrate_cushions, SessionLocal
from backend.services.amazon.retention import purge_old_amazon_data
from backend.services.amazon.types import seed_existing_users
from backend.middleware import AuditMiddleware, BodySizeLimitMiddleware
from backend.web import SecurityHeadersMiddleware, mount_frontend
from backend.services.redact import redact_secrets
from backend.services.job_locks import _bank_sync_lock, _daily_summary_lock
from backend.routers import (
    accounts, auth, budget, categories, credit_cards,
    forecast, history, recurring, transactions, spending,
)
from backend.routers import admin as admin_router_module
from backend.routers import imports as imports_router_module
from backend.routers import amazon as amazon_router_module
from backend.routers import goals as goals_router_module
from backend.routers import networth as networth_router_module
from backend.routers import scenarios as scenarios_router_module
from backend.routers import planned_expenses as planned_expenses_router_module
from backend.routers import reconciliation as reconciliation_router_module
from backend.routers import day_checkpoints as day_checkpoints_router_module
from backend.routers import rules as rules_router_module
from backend.routers import exports as exports_router_module
from backend.routers import data as data_router_module
from backend.routers import bank_sync as bank_sync_router_module
from backend.routers import planned_transfers as planned_transfers_router_module
from backend.routers import verification_flags as verification_flags_router_module
from backend.routers import settings as settings_router_module
from backend.routers import merchants as merchants_router_module
from backend.routers import bill_overrides as bill_overrides_router_module
from backend.routers import adventures as adventures_router_module
from backend.routers import wish_list as wish_list_router_module
from backend.routers import bonus_plans as bonus_plans_router_module
from backend.routers import household_members as household_members_router_module

logger = logging.getLogger(__name__)


_WEEKDAY_ABBREVIATIONS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_WEEKDAY_FULL_NAMES = [
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
]


def _is_digest_day(today: date, digest_day: str) -> bool:
    """True when `today` is the weekday the Weekly Digest's extra content
    (settings.WEEKLY_DIGEST_DAY, APScheduler cron day_of_week format, e.g.
    'fri') gets appended to the Daily Summary email.

    Recognizes the three-letter abbreviation ('fri') and the full weekday
    name ('friday'), both case- and whitespace-insensitive. APScheduler's
    day_of_week field also accepts integers, comma lists ('mon,fri') and
    ranges ('mon-fri'); this helper deliberately does NOT parse those and
    simply returns False for them. That fails open -- the Daily Summary
    still sends (just without the weekly addendum) rather than silently
    dropping mail on a form it can't parse.
    """
    day = digest_day.strip().lower()
    return _WEEKDAY_ABBREVIATIONS[today.weekday()] == day or _WEEKDAY_FULL_NAMES[today.weekday()] == day


# 7, not 5 (the user, 2026-10-04): the Mac sleeps through 5am with the lid shut,
# so the 5am run only ever fired late, on wake. The email shares this hour and
# runs at :15 (below) so it reports post-sync data.
_BANK_SYNC_HOUR = 7
_DAILY_SUMMARY_MINUTE = 15

# Plaid-only syncs through the day, on top of the 7am full sync (2026-10-25).
# Plaid's Link already covers both checking and credit-card accounts through
# one connection, so -- unlike the SimpleFIN-era cards-only afternoon
# refresh it replaces -- there's no separate cards-only pass; each of these
# runs is a full sync scoped to providers={"plaid"}.
_PLAID_EXTRA_HOURS = (11, 15, 19)

# Generous on purpose -- covers "the Mac slept straight through the trigger
# and only woke hours later." APScheduler fires a missed cron trigger once on
# resume if wall-clock time is still within this window of the scheduled
# fire; past it, that day's run is skipped rather than firing something
# arbitrarily stale. This is the "didn't fire at all" half of the fix; the
# "fired but failed" half is _scheduler_sweep below, which doesn't need a
# grace window because it isn't reacting to a missed trigger at all.
_MISFIRE_GRACE_SECONDS = 12 * 3600


def _send_daily_summaries() -> None:
    # Non-blocking: a concurrent caller (the cron trigger and the sweep's own
    # retry can both land on this function within the same tick after the
    # Mac wakes from sleep) finds the lock already held and returns
    # immediately rather than sending the same report twice. See
    # job_locks.py and .superpowers/sdd/sync-race/brief.md.
    if not _daily_summary_lock.acquire(blocking=False):
        logger.info("Daily summary: already running, skipping")
        return
    try:
        _send_daily_summaries_locked()
    finally:
        _daily_summary_lock.release()


def _send_daily_summaries_locked() -> None:
    from backend.database import SessionLocal
    from backend import models
    from backend.services.email_service import send_email_via
    from backend.services.summary_generator import email_subject, generate_daily_summary, generate_weekly_digest
    from backend.services import scheduler_state, app_settings

    # Sync first, always. The report quotes balances, month-to-date spend and
    # upcoming bills, so sending it before the day's sync means mailing
    # yesterday's numbers -- and on a laptop that sleeps, the 5am sync and the
    # 7am email routinely both land late and in whatever order the sweep
    # happens to reach them. Ordering the two triggers isn't enough: this
    # function is also called directly by the sweep and by the Settings
    # "run now" button, so the guarantee belongs here rather than in the
    # schedule.
    #
    # Skipped when the day's sync already succeeded, so the normal 5am-then-7am
    # path costs nothing extra.
    # At most one scheduled report a day. The cron trigger, its misfire
    # catch-up and the sweep can each reach this function; whichever runs
    # second must not mail the household a duplicate. ("Send now" in Settings
    # has its own path and is unaffected.)
    db = SessionLocal()
    try:
        if scheduler_state.succeeded_today(db, "daily_summary"):
            logger.info("Daily summary: already sent today, skipping")
            return
    finally:
        db.close()

    db = SessionLocal()
    try:
        if not scheduler_state.succeeded_today(db, "bank_sync"):
            logger.info("Daily summary: bank sync hasn't succeeded today, syncing first")
            _run_bank_sync()
    except Exception as exc:  # noqa: BLE001 -- a failed sync must not block the report
        # Stale numbers beat no report at all: the user's household reads this
        # every morning, and a bank outage should degrade it, not cancel it.
        logger.error("Daily summary: pre-send bank sync failed, sending anyway: %s", exc)
    finally:
        db.close()

    db = SessionLocal()
    # Read through app_settings so a change made on the Settings page takes
    # effect on the next run without a restart or an .env edit.
    is_digest_day = bool(app_settings.get_effective(db, "WEEKLY_DIGEST_ENABLED")) and _is_digest_day(
        date.today(), app_settings.get_effective(db, "WEEKLY_DIGEST_DAY") or settings.WEEKLY_DIGEST_DAY,
    )
    scheduler_state.record_attempt(db, "daily_summary")
    last_error: str | None = None
    try:
        # No longer filtered on User.email being non-empty: recipients can now
        # come from REPORT_RECIPIENTS instead, so a user with a blank account
        # email can still have a report going to their household. The
        # per-user recipient check below is what decides whether to send.
        #
        # get_recipients() returns the SAME global REPORT_RECIPIENTS list for
        # every active user -- it isn't scoped per-user at all (see its own
        # docstring: "who in the household wants to read this", a shared
        # list, not per-user routing). So a second active User row, however
        # it got there, resolves to the identical inbox and sends a second,
        # independently-generated report to it. Real incident, 2026-09-08:
        # two stray test-fixture users left active in the production
        # database from an earlier debugging session sent the user two extra,
        # garbage-data copies of his real morning report. Tracking who this
        # run has already emailed and skipping already-served recipients on
        # later users closes that off regardless of how a second active user
        # arises, without changing the one-report-per-recipient contract for
        # the common case of exactly one real household account.
        sent_to: set[str] = set()
        users = db.query(models.User).filter(models.User.is_active == True).all()
        for user in users:
            recipients = [r for r in app_settings.get_recipients(db, user) if r not in sent_to]
            if not recipients:
                continue
            accounts = db.query(models.Account).filter(
                models.Account.user_id == user.id,
                models.Account.is_active == True,
            ).all()
            if not accounts:
                continue
            try:
                weekly_digest = None
                if is_digest_day:
                    checking = next((a for a in accounts if a.type == models.AccountType.checking), None)
                    if checking:
                        weekly_digest = generate_weekly_digest(db, user, checking.id)
                # Readings are collected before the send and stored only after
                # one succeeds. Any failure here costs the since-lines (and
                # this email's snapshot), never the email.
                readings = None
                since: dict[str, str] = {}
                since_changes: list = []
                try:
                    from backend.services import metric_history
                    from backend.services.metric_diff import explain_since_last_email, since_last_email
                    from backend.services.summary_generator import SINCE_KEYS, SINCE_RECEIPT_KEYS
                    today = date.today()
                    readings = metric_history.collect_headline_metrics(db, user, today)
                    since = since_last_email(db, user, readings)
                    try:
                        since_changes = explain_since_last_email(
                            db, user, readings, keys=SINCE_KEYS, receipt_keys=SINCE_RECEIPT_KEYS,
                        )
                    except Exception:  # noqa: BLE001 -- the explanation is optional; keep the since-lines and snapshot
                        logger.exception("Daily summary: explaining changes failed for %s", user.username)
                        try:
                            db.rollback()
                        except Exception:  # noqa: BLE001
                            logger.exception("Daily summary: rollback after explain failure failed")
                        since_changes = []
                except Exception:  # noqa: BLE001 -- history must never stop the email
                    logger.exception("Daily summary: since-last-email lines failed for %s", user.username)
                    try:
                        db.rollback()  # a DB-level error must not break the session for the report
                    except Exception:  # noqa: BLE001
                        logger.exception("Daily summary: rollback after history failure failed")
                    readings, since, since_changes = None, {}, []
                snap_box: list = []
                stale_box: list = []
                html_body, text_body = generate_daily_summary(
                    db, user, weekly_digest=weekly_digest, since_lines=since,
                    since_changes=since_changes, snapshot_out=snap_box,
                    stale_out=stale_box,
                )
                subject = email_subject(
                    snap_box[0] if snap_box else None, date.today(), weekly_digest is not None,
                    stale=bool(stale_box and stale_box[0]),
                )
                any_sent = False
                for recipient in recipients:
                    ok, err = send_email_via(db, recipient, subject, html_body, text_body)
                    # Marked whether or not the send succeeded: the goal is
                    # "at most one attempt per recipient per run", not just
                    # "at most one success" -- a later user's report is no
                    # more likely to succeed for the same broken address.
                    sent_to.add(recipient)
                    if not ok:
                        last_error = f"{recipient}: {err}"
                    else:
                        any_sent = True
                if any_sent and readings:
                    try:
                        metric_history.record_snapshot(db, user, "email", readings=readings)
                    except Exception:  # noqa: BLE001 -- the email already went out
                        logger.exception("Daily summary: email snapshot failed for %s", user.username)
                        db.rollback()
            except Exception as exc:
                logger.error("Summary failed for %s: %s", user.username, redact_secrets(str(exc)))
                last_error = f"{user.username}: {exc}"
        # A per-user exception is caught above and never propagates, so
        # "the function returned" cannot itself signal success -- a bad SMTP
        # config would otherwise get recorded as a successful run forever.
        if last_error:
            scheduler_state.record_failure(db, "daily_summary", last_error)
        else:
            scheduler_state.record_success(db, "daily_summary")
    finally:
        db.close()


def _run_bank_sync() -> None:
    # Non-blocking: the cron trigger firing on resume (misfire_grace_time)
    # and the sweep's own due_for_retry catch-up can both call this function
    # within the same tick. Both running at once is the actual root cause of
    # the double-inserted transactions this guards against -- each one's
    # duplicate check in import_service.run_import only sees committed rows,
    # so a second concurrent run doesn't see the first's still-in-flight
    # inserts. See job_locks.py and .superpowers/sdd/sync-race/brief.md.
    if not _bank_sync_lock.acquire(blocking=False):
        logger.info("Bank sync: already running, skipping")
        return
    try:
        _run_bank_sync_locked()
    finally:
        _bank_sync_lock.release()


def _run_plaid_sync() -> None:
    """Plaid-only sync for the 11am/3pm/7pm slots. Shares _bank_sync_lock so
    it can never overlap the 7am full sync or a manual Sync Now (the
    double-insert race job_locks.py guards against). No missed-run retry: a
    skipped run is simply picked up by the next scheduled Plaid sync or the
    next 7am full sync."""
    if not _bank_sync_lock.acquire(blocking=False):
        logger.info("Plaid sync: a bank sync is already running, skipping")
        return
    try:
        from backend.database import SessionLocal
        from backend.services.bank_sync_service import sync_all
        db = SessionLocal()
        try:
            sync_all(db, providers={"plaid"})
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001 -- a failed sync must not kill the scheduler
        logger.error("Plaid sync failed: %s", exc)
    finally:
        _bank_sync_lock.release()


def _run_bank_sync_locked() -> None:
    from backend.database import SessionLocal
    from backend import models
    from backend.services.bank_sync_service import sync_all
    from backend.services.transfer_verification import verify_scheduled_transfers
    from backend.services import scheduler_state
    db = SessionLocal()
    scheduler_state.record_attempt(db, "bank_sync")
    try:
        sync_all(db)
        for user in db.query(models.User).filter(models.User.is_active == True).all():
            try:
                verify_scheduled_transfers(db, user.id)
            except Exception as exc:
                logger.error("Transfer verification failed for %s: %s", user.username, exc)
                db.rollback()
        # sync_connection is the only writer of BankConnection.status/last_error
        # and already isolates per-connection failures, so it's the more
        # precise signal for "did the sync actually work" than this
        # function's own control flow, which -- like the summary job -- never
        # raises on a per-connection failure.
        #
        # Only non-Plaid connections decide the job's outcome. A failed
        # bank_sync makes the sweep re-run the whole sync (SimpleFIN too) about
        # three times an hour, which would burn SimpleFIN's daily quota every
        # time a Plaid bank needs a re-login. Errored Plaid connections are
        # logged instead: they get three more runs a day and a Reconnect button.
        all_errored = db.query(models.BankConnection).filter(
            models.BankConnection.status == models.BankConnectionStatus.error,
        ).all()
        plaid_errored = [c for c in all_errored if c.provider == "plaid"]
        errored = [c for c in all_errored if c.provider != "plaid"]
        if plaid_errored:
            logger.warning(
                "Bank sync: Plaid connections in error (not retried by the sweep): %s",
                "; ".join(f"{c.id}: {redact_secrets(c.last_error or '')}" for c in plaid_errored),
            )
        if errored:
            scheduler_state.record_failure(
                db, "bank_sync", "; ".join(f"{c.id}: {c.last_error}" for c in errored),
            )
        else:
            scheduler_state.record_success(db, "bank_sync")
    except Exception as exc:
        logger.error("Bank sync job failed: %s", redact_secrets(str(exc)))
        scheduler_state.record_failure(db, "bank_sync", str(exc))
    finally:
        db.close()


def _scheduler_sweep() -> None:
    """Runs every _SWEEP_MINUTES. Catches the failure shape misfire_grace_time
    can't: a trigger that DID fire (the process was awake and running) but the
    job failed -- most often no network yet in the first few minutes after a
    scheduled wake. Idempotent by construction: both jobs are safe to re-run
    (sync dedupes by external_id, the email loop just sends the same day's
    summary again), so a retry that turns out to have been unnecessary
    (e.g. a slow success landed between the miss check and the retry) costs
    nothing beyond one redundant run."""
    from backend.database import SessionLocal
    from backend.services import scheduler_state, app_settings
    db = SessionLocal()
    try:
        if scheduler_state.due_for_retry(db, "bank_sync", target_hour=_BANK_SYNC_HOUR):
            logger.info("Scheduler sweep: bank_sync missed today, retrying")
            _run_bank_sync()
        summary_hour = app_settings.get_effective(db, "DAILY_SUMMARY_HOUR")
        if summary_hour is None:
            summary_hour = settings.DAILY_SUMMARY_HOUR
        # The cron trigger's own hour is fixed at process start (APScheduler
        # reads it once), so changing the hour on the Settings page takes full
        # effect on the next restart. Until then the sweep is what honours it:
        # it re-checks every 20 minutes and fires the job once the new hour has
        # passed without a success, so a changed hour still sends the same day.
        if _bank_sync_lock.locked():
            # A sync is mid-run in another thread (the cron job); sending now
            # would email pre-sync numbers. The next sweep picks it up.
            logger.info("Scheduler sweep: bank sync in progress, holding daily_summary")
        elif scheduler_state.due_for_retry(
            db, "daily_summary", target_hour=summary_hour, target_minute=_DAILY_SUMMARY_MINUTE,
        ):
            logger.info("Scheduler sweep: daily_summary missed today, retrying")
            _send_daily_summaries()
        # Start-of-month forecast for the Dashboard's Balance Flow card. Cheap
        # no-op once saved; guarded so a failure can't block the jobs above.
        try:
            from backend.services.forecast_baseline import ensure_baselines_for_all
            ensure_baselines_for_all(db, date.today())
        except Exception:
            logger.exception("Scheduler sweep: forecast baseline step failed")
        # Keep every bonus item's amount equal to its next payout -- GET
        # /bonus-plans can't do this write itself (a View Only account hits
        # it too), so the sweep is what keeps a quiet account's figure from
        # going stale between a POST/PUT/salary edit. Guarded the same way
        # as the baseline step above.
        try:
            from backend import models
            from backend.services.bonus_plans import refresh_item_amounts
            user_ids = [row[0] for row in db.query(models.BonusPlan.user_id).distinct().all()]
            for user_id in user_ids:
                user = db.get(models.User, user_id)
                if user:
                    refresh_item_amounts(db, user, date.today())
        except Exception:
            logger.exception("Scheduler sweep: bonus plan refresh step failed")
        # Once a scheduled amount change's effective date arrives, promote it
        # into amount so every other reader (which only ever cares about
        # "now") is automatically correct. Guarded like the rest.
        try:
            from backend.services.pending_amount import promote_due_pending_amounts
            promoted = promote_due_pending_amounts(db, date.today())
            if promoted:
                logger.info("Scheduler sweep: promoted pending amount change for recurring items %s", promoted)
        except Exception:
            logger.exception("Scheduler sweep: pending amount promotion step failed")
        # Record once when the calculation rules change, so history can say
        # "the rules changed" rather than blame the data. Guarded like the rest.
        try:
            from backend.services.metric_history import record_if_calc_changed
            record_if_calc_changed(db)
        except Exception:
            logger.exception("Scheduler sweep: calc-change history step failed")
    finally:
        db.close()


def _run_amazon_purge() -> None:
    """Drop Amazon items/refunds past the retention window. Never raises: a
    failed purge must not stop startup or kill the scheduler."""
    try:
        with SessionLocal() as db:
            purge_old_amazon_data(db, date.today())
    except Exception:  # noqa: BLE001 -- retention is housekeeping, not critical
        logger.exception("Amazon retention purge failed")


def _run_amazon_retype() -> None:
    """Add missing default Amazon rules and type untyped items. Never raises."""
    try:
        with SessionLocal() as db:
            seed_existing_users(db)
    except Exception:  # noqa: BLE001 -- housekeeping, not critical
        logger.exception("Amazon default typing failed")


_SWEEP_MINUTES = 20

_scheduler = BackgroundScheduler()
_scheduler.add_job(
    _send_daily_summaries, "cron", hour=settings.DAILY_SUMMARY_HOUR, minute=_DAILY_SUMMARY_MINUTE,
    misfire_grace_time=_MISFIRE_GRACE_SECONDS,
)
_scheduler.add_job(
    _run_bank_sync, "cron", hour=_BANK_SYNC_HOUR,
    misfire_grace_time=_MISFIRE_GRACE_SECONDS,
)
_scheduler.add_job(
    _run_plaid_sync, "cron", hour=",".join(str(h) for h in _PLAID_EXTRA_HOURS),
    misfire_grace_time=_MISFIRE_GRACE_SECONDS,
)
_scheduler.add_job(
    _run_amazon_purge, "cron", hour=3, minute=30,
    misfire_grace_time=_MISFIRE_GRACE_SECONDS,
)
_scheduler.add_job(_scheduler_sweep, "interval", minutes=_SWEEP_MINUTES)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    os.makedirs("data", exist_ok=True)
    create_tables()
    upgrade_schema()
    upgrade_categories()
    # Data migration, held until Dan approves: folds the retired cushions into
    # users.safety_cushion. Without the flag nothing is written.
    if os.environ.get("CUSHION_MIGRATION_APPLY") == "1":
        with SessionLocal() as _db:
            for line in migrate_cushions(_db, apply=True):
                logger.info("cushion migration: %s", line)
    if settings.AMAZON_PURGE_ON_STARTUP:
        try:
            _run_amazon_purge()
        except Exception:  # noqa: BLE001 -- never block startup on housekeeping
            logger.exception("Amazon retention purge failed at startup")
    if settings.AMAZON_RETYPE_ON_STARTUP:
        try:
            _run_amazon_retype()
        except Exception:  # noqa: BLE001 -- never block startup on housekeeping
            logger.exception("Amazon default typing failed at startup")
    scheduler_on = settings.SCHEDULER_ENABLED
    if scheduler_on:
        _scheduler.start()
    yield
    if scheduler_on:
        _scheduler.shutdown(wait=False)


app = FastAPI(
    title="OfflineBudget",
    description="Forecasting-first personal budget tracker",
    version="2.0.0",
    docs_url="/api/docs" if settings.API_DOCS_ENABLED else None,
    redoc_url="/api/redoc" if settings.API_DOCS_ENABLED else None,
    openapi_url="/api/openapi.json" if settings.API_DOCS_ENABLED else None,
    lifespan=_lifespan,
)

app.add_middleware(AuditMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Added last = outermost: oversize uploads are refused before auth or parsing.
app.add_middleware(BodySizeLimitMiddleware)

api_router = APIRouter(prefix="/api")
api_router.include_router(auth.router)
api_router.include_router(accounts.router)
api_router.include_router(categories.router)
api_router.include_router(recurring.router)
api_router.include_router(forecast.router)
api_router.include_router(history.router)
api_router.include_router(transactions.router)
api_router.include_router(budget.router)
api_router.include_router(credit_cards.router)
api_router.include_router(spending.router)
api_router.include_router(admin_router_module.router)
api_router.include_router(imports_router_module.router)
api_router.include_router(amazon_router_module.router)
api_router.include_router(goals_router_module.router)
api_router.include_router(networth_router_module.router)
api_router.include_router(scenarios_router_module.router)
api_router.include_router(planned_expenses_router_module.router)
api_router.include_router(reconciliation_router_module.router)
api_router.include_router(day_checkpoints_router_module.router)
api_router.include_router(rules_router_module.router)
api_router.include_router(exports_router_module.router)
api_router.include_router(data_router_module.router)
api_router.include_router(bank_sync_router_module.router)
api_router.include_router(planned_transfers_router_module.router)
api_router.include_router(verification_flags_router_module.router)
api_router.include_router(settings_router_module.router)
api_router.include_router(merchants_router_module.router)
api_router.include_router(bill_overrides_router_module.router)
api_router.include_router(adventures_router_module.router)
api_router.include_router(wish_list_router_module.router)
api_router.include_router(bonus_plans_router_module.router)
api_router.include_router(household_members_router_module.router)


@api_router.get("/health", tags=["health"])
def health():
    return {"status": "ok", "version": "2.0.0"}


app.include_router(api_router)

# Last, so the SPA catch-all never shadows an API route.
if settings.FRONTEND_DIST_DIR:
    mount_frontend(app, settings.FRONTEND_DIST_DIR)
