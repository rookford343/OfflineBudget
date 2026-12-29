"""Amazon order data is kept for the last AMAZON_RETENTION_YEARS years only."""
import logging
from datetime import date

from sqlalchemy.orm import Session

from backend import models
from backend.services.amazon.match import rematch

logger = logging.getLogger(__name__)

AMAZON_RETENTION_YEARS = 3


def amazon_cutoff(today: date) -> date:
    """Oldest date still kept: `today` minus the retention window (Feb 29 -> Feb 28)."""
    years = today.year - AMAZON_RETENTION_YEARS
    try:
        return today.replace(year=years)
    except ValueError:  # Feb 29 into a non-leap year
        return today.replace(year=years, day=28)


def purge_old_amazon_data(db: Session, today: date) -> tuple[int, int]:
    """Delete items/refunds older than the cutoff for every user, then re-match
    the affected users so charge claims stay consistent. Rules, remembered
    types and import rows are kept. Returns (items_deleted, refunds_deleted)."""
    cutoff = amazon_cutoff(today)
    old_items = db.query(models.AmazonOrderItem).filter(models.AmazonOrderItem.order_date < cutoff)
    old_refunds = db.query(models.AmazonRefund).filter(models.AmazonRefund.refund_date < cutoff)
    users = {u for (u,) in old_items.with_entities(models.AmazonOrderItem.user_id).distinct()}
    users |= {u for (u,) in old_refunds.with_entities(models.AmazonRefund.user_id).distinct()}
    items_deleted = old_items.delete(synchronize_session=False)
    refunds_deleted = old_refunds.delete(synchronize_session=False)
    db.commit()
    failed = 0
    for user_id in sorted(users):
        try:
            rematch(db, user_id)
        except Exception:  # noqa: BLE001 -- one user's failure must not skip the rest
            db.rollback()
            failed += 1
    if failed:
        logger.error("Amazon retention purge: re-match failed for %d user(s)", failed)
    if items_deleted or refunds_deleted:
        logger.info("Amazon retention purge: removed %d items and %d refunds older than %s",
                    items_deleted, refunds_deleted, cutoff)
    return items_deleted, refunds_deleted
