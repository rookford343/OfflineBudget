#!/usr/bin/env python3
"""
One-off backfill of `purchase_date` on rows Plaid already imported.

Rows synced before the purchase_date column existed carry only the posting
date. For each Plaid connection this pulls the transaction history from
`/transactions/get` over [earliest Plaid-row posting date - 10 days, today]
and copies Plaid's `authorized_date` onto the matching local rows. A local row
matches by `external_id = "plaid:<id>"` or, for rows the Plaid cutover matched
to an older SimpleFIN/CSV row, `alt_external_id = "plaid:<id>"`.

Only rows whose purchase_date is NULL are filled; a row the user edited
(notes on a transaction, a retyped card description) is left alone, as is any
row Plaid has no authorized_date for. Nothing is committed until every
connection has been read, so a Plaid error leaves the database untouched.

Output is counts only -- never amounts, merchants, ids or tokens.

Run from project root (dry-run is the default and writes nothing):
    uv run --locked python scripts/backfill_purchase_dates.py
    uv run --locked python scripts/backfill_purchase_dates.py --apply

Respects DATABASE_URL. Back up the database before --apply.
Run after scripts/deploy.sh (needs the purchase_date column).
"""
import argparse
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import or_  # noqa: E402

from backend import models  # noqa: E402
from backend.database import SessionLocal  # noqa: E402
from backend.services import plaid_client  # noqa: E402
from backend.services.crypto import decrypt  # noqa: E402
from backend.services.plaid_client import PlaidError  # noqa: E402
from backend.services.plaid_sync_service import _user_edited  # noqa: E402

LAG_DAYS = 10
# Test seam: an httpx transport handed to every Plaid call. None in real runs.
_transport = None


def _plaid_ids(row) -> list[str]:
    return [i[len("plaid:"):] for i in (row.external_id, row.alt_external_id) if i and i.startswith("plaid:")]


def _connection_rows(db, connection):
    """Local rows on this connection's linked accounts/cards that carry a Plaid id."""
    rows = []
    for link in connection.links:
        if link.local_account_id:
            m = models.Transaction
            q = db.query(m).filter(m.user_id == connection.user_id, m.account_id == link.local_account_id)
        elif link.local_credit_card_id:
            m = models.CreditCardTransaction
            q = db.query(m).filter(m.user_id == connection.user_id, m.card_id == link.local_credit_card_id)
        else:
            continue
        rows.extend(q.filter(or_(m.external_id.like("plaid:%"), m.alt_external_id.like("plaid:%"))).all())
    return rows


def backfill(db, *, apply: bool, transport=None, today: date | None = None) -> dict:
    """Fill NULL purchase_dates from Plaid. Stages changes on `db` only when
    `apply`; the caller commits (or rolls back on PlaidError). Returns counts."""
    today = today or date.today()
    totals = {"connections": 0, "matched": 0, "filled": 0, "would_fill": 0, "skipped": 0}
    for connection in db.query(models.BankConnection).filter(models.BankConnection.provider == "plaid").all():
        rows = _connection_rows(db, connection)
        counts = {"rows": len(rows), "matched": 0, "filled": 0, "would_fill": 0, "skipped": 0}
        if rows:
            start = min(r.date for r in rows) - timedelta(days=LAG_DAYS)
            token = decrypt(connection.access_url_encrypted)
            authorized = {
                t.id: t.authorized_date
                for t in plaid_client.get_transactions(token, start, today, transport=transport)
            }
            for row in rows:
                found = [authorized[i] for i in _plaid_ids(row) if i in authorized]
                if not found:
                    counts["skipped"] += 1
                    continue
                counts["matched"] += 1
                new = found[0]
                if row.purchase_date is not None or new is None or _user_edited(row):
                    counts["skipped"] += 1
                elif apply:
                    row.purchase_date = new
                    counts["filled"] += 1
                else:
                    counts["would_fill"] += 1
        totals["connections"] += 1
        for k in ("matched", "filled", "would_fill", "skipped"):
            totals[k] += counts[k]
        print(f"connection {totals['connections']}: rows={counts['rows']} matched={counts['matched']} "
              f"filled={counts['filled']} would_fill={counts['would_fill']} skipped={counts['skipped']}")
    return totals


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="report only (default)")
    mode.add_argument("--apply", action="store_true", help="write purchase dates")
    args = ap.parse_args(argv)

    db = SessionLocal()
    try:
        totals = backfill(db, apply=args.apply, transport=_transport)
        if args.apply:
            db.commit()
        else:
            db.rollback()
    except PlaidError as exc:
        db.rollback()
        print(f"Plaid error ({exc.code}); nothing was written.")
        return 1
    print(f"{'applied' if args.apply else 'dry-run'}: connections={totals['connections']} "
          f"matched={totals['matched']} filled={totals['filled']} would_fill={totals['would_fill']} "
          f"skipped={totals['skipped']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
