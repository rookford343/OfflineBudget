"""Plain-language causes for a change between two readings of one figure.

`explain_change` compares two stored readings (value receipts and the sources
record kept beside them, see services/metric_history.py) and names what moved:
a new month, a rules change, pending or posted rows that arrived or went away,
and the receipt lines whose amounts differ. It reads stored snapshots and the
few posted rows between them; it never recomputes a figure.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from itertools import combinations
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy.orm import Session

from backend import models, schemas
from backend.services.calc_version import CALC_CHANGELOG, CALC_VERSION
from backend.services.metric_history import (
    MetricReadingData,
    collect_sources,
    latest_snapshot,
)
from backend.services.primary_account import primary_checking

logger = logging.getLogger(__name__)

CENT = Decimal("0.01")
MINUS = "−"
# Receipt rows that restate other rows rather than carry money of their own.
SKIPPED_OPS = frozenset({"result", "divide"})
_LOWS = ("next_month_minimum", "lookahead_minimum")
_PREFIXES = ("safety_margin",)


@dataclass(frozen=True)
class LineChange:
    label: str
    old: Decimal | None  # None = the line was absent
    new: Decimal | None


@dataclass(frozen=True)
class Cause:
    """One reason, as text. A grouped cause also carries its head and items so
    `summarize` can cut it to a number of items."""
    text: str
    amount: Decimal | None
    head: str = ""
    items: tuple[str, ...] = ()
    rows: tuple[tuple[str, Decimal | None], ...] = ()  # (name, amount) per item, for the app
    short: str = ""  # headline form of a line cause, without its amount
    parent_key: str = ""  # set on a "Same causes as ..." placeholder: the listed figure it points at
    # What a row's stored amount multiplies by to read as money in (+) / out (-):
    # +1 for checking rows (stored positive = credit), -1 for card rows (stored
    # positive = charge), 0 when unknown (shown unsigned).
    flow: int = 0


def money(amount: Decimal) -> str:
    return f"${abs(amount):,.2f}"


def signed_money(amount: Decimal) -> str:
    return f"{MINUS if amount.quantize(CENT) < 0 else '+'}{money(amount)}"


# ── Receipt lines ────────────────────────────────────────────────────────────

def _differs(old: Decimal | None, new: Decimal | None) -> bool:
    if old is None and new is None:
        return False
    if old is None or new is None:
        return abs(old if new is None else new) >= CENT
    return abs(new - old) >= CENT


def _keyed(items) -> dict[tuple[str, int], object]:
    """Items by (label, nth time the label appears), so repeated labels never collide."""
    seen: dict[str, int] = {}
    out: dict[tuple[str, int], object] = {}
    for item in items:
        n = seen.get(item.label, 0)
        seen[item.label] = n + 1
        out[(item.label, n)] = item
    return out


def _rows(explanation: schemas.Explanation) -> dict[tuple[str, int], schemas.ExplainRow]:
    return _keyed(r for r in explanation.rows if r.op not in SKIPPED_OPS)


def _kids(row: schemas.ExplainRow) -> dict[tuple[str, int], schemas.ExplainChild]:
    return _keyed([*row.children, *row.informational_children])


def _child_changes(
    before: schemas.ExplainRow, after: schemas.ExplainRow, breakdown_only: bool = False,
) -> list[LineChange]:
    """The child lines of one receipt row whose amounts differ. With
    `breakdown_only`, an informational child on one side only is left out: it
    is not part of the row's arithmetic."""
    old_kids, new_kids = _kids(before), _kids(after)
    info = {id(c) for c in (*before.informational_children, *after.informational_children)}
    changes: list[LineChange] = []
    for ckey in [*old_kids, *(k for k in new_kids if k not in old_kids)]:
        if breakdown_only and (ckey in old_kids) != (ckey in new_kids) \
                and id(old_kids.get(ckey) or new_kids[ckey]) in info:
            continue
        c_old = old_kids[ckey].amount if ckey in old_kids else None
        c_new = new_kids[ckey].amount if ckey in new_kids else None
        if _differs(c_old, c_new):
            changes.append(LineChange(ckey[0], c_old, c_new))
    return changes


def diff_explanations(old: schemas.Explanation, new: schemas.Explanation) -> list[LineChange]:
    """The deepest receipt lines whose amounts differ. A row whose children
    changed is reported by those children, not by the row itself."""
    old_rows, new_rows = _rows(old), _rows(new)
    changes: list[LineChange] = []
    for key in [*old_rows, *(k for k in new_rows if k not in old_rows)]:
        before, after = old_rows.get(key), new_rows.get(key)
        if before is None or after is None:
            line = LineChange(
                key[0],
                None if before is None else before.amount,
                None if after is None else after.amount,
            )
            if _differs(line.old, line.new):
                changes.append(line)
            continue
        child_changes = _child_changes(before, after)
        if child_changes:
            changes.extend(child_changes)
        elif _differs(before.amount, after.amount):
            changes.append(LineChange(key[0], before.amount, after.amount))
    return changes


def _signed(row: schemas.ExplainRow | None) -> Decimal | None:
    """A row's amount as it adds into the result: a subtracted row is negative."""
    if row is None:
        return None
    return -row.amount if row.op == "subtract" else row.amount


def math_lines(old: schemas.Explanation, new: schemas.Explanation) -> list[schemas.HistoryMathLine]:
    """Every receipt line of both readings whose own amount moved, or that is
    one-sided (added/removed), or whose children changed under an unchanged
    net -- signed so each line's change (new minus old) sums to the figure's
    overall change, in the order `diff_explanations` walks them. A line's
    parts are its child lines that changed, signed like the line itself."""
    old_rows, new_rows = _rows(old), _rows(new)
    lines: list[schemas.HistoryMathLine] = []
    for key in [*old_rows, *(k for k in new_rows if k not in old_rows)]:
        before, after = old_rows.get(key), new_rows.get(key)
        sign = -1 if (before or after).op == "subtract" else 1
        if before is None or after is None:
            # A row that appeared or vanished (a ladder group that emptied or
            # began): its own children are the parts, so the receipt still
            # names the items. Informational children are not arithmetic.
            only = after or before
            side = 1 if before is None else -1
            parts = [
                schemas.HistoryMathPart(label=c.label, delta=side * sign * c.amount)
                for c in only.children if abs(c.amount) >= CENT
            ]
        else:
            parts = [
                schemas.HistoryMathPart(label=c.label, delta=sign * ((c.new or Decimal("0")) - (c.old or Decimal("0"))))
                for c in _child_changes(before, after, breakdown_only=True)
            ]
        old_amt, new_amt = _signed(before), _signed(after)
        if before is not None and after is not None and old_amt == new_amt and not parts:
            continue
        lines.append(schemas.HistoryMathLine(
            label=key[0], old=old_amt, new=new_amt, parts=parts,
        ))
    return lines


def _line_cause(change: LineChange) -> Cause:
    if change.old is None:
        return Cause(f"{change.label} added ({money(change.new)})", change.new,
                     short=f"{change.label} added")
    if change.new is None:
        return Cause(f"{change.label} removed ({money(change.old)})", -change.old,
                     short=f"{change.label} removed")
    delta = change.new - change.old
    return Cause(f"{change.label} {signed_money(delta)}", delta, short=f"{change.label} changed")


# ── Source events ────────────────────────────────────────────────────────────

def _feeds_card(metric_key: str, card_id: int) -> bool:
    if metric_key.startswith("card_payment:"):
        return metric_key == f"card_payment:{card_id}"
    return (
        metric_key in ("left_to_spend", "available_to_spend", *_LOWS)
        or metric_key.startswith(("spendable_", *_PREFIXES))
    )


def _feeds_checking_posted(metric_key: str) -> bool:
    return metric_key in ("available_to_spend", "checking_balance", *_LOWS) or metric_key.startswith(_PREFIXES)


def _feeds_checking_pending(metric_key: str) -> bool:
    return metric_key in ("checking_balance", *_LOWS) or metric_key.startswith(_PREFIXES)


@dataclass
class _Item:
    owner_id: int
    owner: str
    name: str
    amount: Decimal


def _load(sources_json: str) -> dict:
    return json.loads(sources_json)


def _pending_items(rows: list[dict], owner_id_key: str, owner_key: str, name_key: str) -> dict[str, _Item]:
    return {
        r["external_id"]: _Item(r[owner_id_key], r[owner_key], r[name_key], Decimal(r["amount"]))
        for r in rows
    }


def _take_match(posted: list[_Item], pending: _Item) -> bool:
    """Remove and report a posted row on the same card/account with the same amount."""
    for i, row in enumerate(posted):
        if row.owner_id == pending.owner_id and row.amount == pending.amount:
            del posted[i]
            return True
    return False


def _unmatched(pending: list[_Item], posted: list[_Item]) -> list[_Item]:
    return [p for p in pending if not _take_match(posted, p)]


_SPLIT_MAX_PARTS = 4
_SPLIT_MAX_ROWS = 12


def _total(rows: list[_Item]) -> Decimal:
    return sum((row.amount for row in rows), Decimal("0"))


def _take_split(posted: list[_Item], pending: _Item) -> bool:
    """Remove 2-4 posted rows on the same card/account that sum exactly to `pending`.

    A merchant sometimes posts one pending charge as several rows, all of the
    pending amount's sign. Smallest subset
    wins; among equal sizes the earliest rows (list order). Skipped when the owner
    has more than _SPLIT_MAX_ROWS candidates, to cap the search.
    """
    owned = [i for i, row in enumerate(posted) if row.owner_id == pending.owner_id]
    if len(owned) > _SPLIT_MAX_ROWS:
        return False
    # A posted row of the opposite sign (a refund beside charges) is never a part.
    idx = [i for i in owned if (posted[i].amount < 0) == (pending.amount < 0)]
    for size in range(2, _SPLIT_MAX_PARTS + 1):
        for combo in combinations(idx, size):
            if _total([posted[i] for i in combo]) == pending.amount:
                for i in reversed(combo):
                    del posted[i]
                return True
    return False


def _unmatched_gone(pending: list[_Item], posted: list[_Item]) -> list[_Item]:
    """Gone pending: exact one-to-one first for all, then split matching on the rest."""
    left = _unmatched(pending, posted)
    return [p for p in left if not _take_split(posted, p)]


def _group(kind_text: str, owner: str, items: list[_Item], *, plural: str, singular: str,
           flow: int = 0) -> Cause:
    noun = singular if len(items) == 1 else plural
    head = kind_text.format(owner=owner, noun=noun)
    shown = tuple(f"{i.name} {money(i.amount)}" for i in items)
    rows = tuple((i.name, i.amount) for i in items)
    total = sum((i.amount for i in items), start=Decimal("0"))
    return Cause(f"{head}: {', '.join(shown)}", total, head=head, items=shown, rows=rows, flow=flow)


def _by_owner(items: list[_Item]) -> list[tuple[int, str, list[_Item]]]:
    grouped: dict[int, tuple[str, list[_Item]]] = {}
    for item in items:
        grouped.setdefault(item.owner_id, (item.owner, []))[1].append(item)
    return [(oid, name, rows) for oid, (name, rows) in sorted(grouped.items())]


def _source_causes(
    db: Session, user_id: int, metric_key: str, prev: models.MetricSnapshot, cur: models.MetricSnapshot,
) -> list[Cause]:
    old, new = _load(prev.sources_json), _load(cur.sources_json)
    causes: list[Cause] = []
    # Posted rows count as new when they were added to the database between the
    # two recordings (created_at, naive UTC like taken_at) and dated no earlier
    # than the previous reading's month, so an old-dated import is not blamed.
    # Rows without a created_at never match. Row ids are not used: they are
    # reused after "clear all transactions".
    window_start = prev.as_of.replace(day=1)

    # Card rows: pending that appeared or went away, and posted rows in between.
    old_p = _pending_items(old["card_pending"], "card_id", "card", "merchant")
    new_p = _pending_items(new["card_pending"], "card_id", "card", "merchant")
    new_pending = [v for k, v in new_p.items() if k not in old_p]
    gone_pending = [v for k, v in old_p.items() if k not in new_p]
    posted_rows = db.query(models.CreditCardTransaction).filter(
        models.CreditCardTransaction.user_id == user_id,
        models.CreditCardTransaction.created_at > prev.taken_at,
        models.CreditCardTransaction.created_at <= cur.taken_at,
        models.CreditCardTransaction.date >= window_start,
    ).order_by(models.CreditCardTransaction.id).all()
    card_names = {c.id: c.name for c in db.query(models.CreditCard).filter(
        models.CreditCard.user_id == user_id).all()}
    posted = [
        _Item(r.card_id, card_names.get(r.card_id, "card"), r.merchant, Decimal(str(r.amount)))
        for r in posted_rows
    ]
    new_pending = _unmatched(new_pending, posted)
    gone_pending = _unmatched_gone(gone_pending, posted)
    causes += _grouped_causes(
        new_pending, gone_pending, posted, lambda oid: _feeds_card(metric_key, oid),
        pending_noun=("charge", "charges"), posted_noun=("transaction", "transactions"),
        flow=-1,  # card rows: stored positive = charge = money out
    )

    # Checking rows, on the primary checking account.
    old_c = _pending_items(old["checking_pending"], "account_id", "account", "description")
    new_c = _pending_items(new["checking_pending"], "account_id", "account", "description")
    c_new = [v for k, v in new_c.items() if k not in old_c]
    c_gone = [v for k, v in old_c.items() if k not in new_c]
    account = primary_checking(db, user_id)
    c_posted: list[_Item] = []
    if account is not None:
        rows = db.query(models.Transaction).filter(
            models.Transaction.user_id == user_id,
            models.Transaction.account_id == account.id,
            models.Transaction.is_actual == True,  # noqa: E712
            models.Transaction.created_at > prev.taken_at,
            models.Transaction.created_at <= cur.taken_at,
            models.Transaction.date >= window_start,
        ).order_by(models.Transaction.id).all()
        c_posted = [_Item(account.id, account.name, r.description, Decimal(str(r.amount))) for r in rows]
    c_new = _unmatched(c_new, c_posted)
    c_gone = _unmatched_gone(c_gone, c_posted)
    causes += _grouped_causes(
        c_new, c_gone, c_posted,
        lambda _oid: _feeds_checking_pending(metric_key),
        pending_noun=("charge", "charges"), posted_noun=("transaction", "transactions"),
        posted_feeds=lambda _oid: _feeds_checking_posted(metric_key),
        flow=1,  # checking rows: stored positive = credit = money in
    )
    return causes


def _grouped_causes(new_pending, gone_pending, posted, feeds, *, pending_noun, posted_noun,
                    flow: int, posted_feeds=None) -> list[Cause]:
    posted_feeds = posted_feeds or feeds
    owners = sorted({i.owner_id for i in [*new_pending, *gone_pending, *posted]})
    out: list[Cause] = []
    for oid in owners:
        for rows, text, noun, gate in (
            (new_pending, "new pending {owner} {noun}", pending_noun, feeds),
            (gone_pending, "pending {owner} {noun} dropped", pending_noun, feeds),
            (posted, "new {owner} {noun}", posted_noun, posted_feeds),
        ):
            mine = [r for r in rows if r.owner_id == oid]
            if mine and gate(oid):
                out.append(_group(text, mine[0].owner, mine, singular=noun[0], plural=noun[1], flow=flow))
    return out


# ── Public ───────────────────────────────────────────────────────────────────

# A week or day figure is its parent figure divided down, so its receipt has
# the parent as a row. That row's only cause would read "<parent> $X"; the
# parent's own causes explain it instead. Verified against the receipts built
# in budget_snapshot.py: each tree starts with its parent's label.
DERIVED_FROM: dict[str, str] = {
    "spendable_week": "left_to_spend",
    "spendable_today": "spendable_week",
    "safety_margin_week": "safety_margin",
    "safety_margin_today": "safety_margin_week",
}
_MAX_INHERIT_DEPTH = 3
_NOTHING_NAMED = "inputs changed"


def _reading_of(snapshot: models.MetricSnapshot, key: str) -> models.MetricReading | None:
    return next((r for r in snapshot.readings if r.metric_key == key), None)


def _inherited(cause: Cause) -> Cause:
    """A parent's cause shown under its derived figure: in the parent's units,
    so no amount is carried (grouped items keep their names only)."""
    if cause.head:
        names = tuple(name for name, _ in cause.rows)
        return Cause(f"{cause.head}: {', '.join(names)}", None, head=cause.head, items=names,
                     rows=tuple((name, None) for name in names))
    return Cause(cause.short or cause.text, None, short=cause.short)


def _parent_causes(
    db: Session, user_id: int, metric_key: str, prev: models.MetricReading, cur: models.MetricReading,
    own: list[Cause], depth: int,
) -> tuple[str, list[Cause]] | None:
    """(parent row label, the parent's causes not already in `own`), or None
    when this figure has no parent, the parent is missing from either snapshot,
    or the parent has nothing nameable."""
    parent_key = DERIVED_FROM.get(metric_key)
    if parent_key is None or depth >= _MAX_INHERIT_DEPTH:
        return None
    prev_parent, cur_parent = _reading_of(prev.snapshot, parent_key), _reading_of(cur.snapshot, parent_key)
    if prev_parent is None or cur_parent is None:
        return None
    parent = explain_change(db, user_id, parent_key, prev_parent, cur_parent, _depth=depth + 1)
    texts = {c.text for c in own}
    fresh = [c for c in parent if c.text not in texts and c.text != _NOTHING_NAMED]
    return (cur_parent.label, fresh) if fresh else None


def explain_change(
    db: Session, user_id: int, metric_key: str,
    prev: models.MetricReading, cur: models.MetricReading, *, _depth: int = 0,
) -> list[Cause]:
    """Why `metric_key` differs between two readings: a calculation change
    leads unconditionally when the rules changed, then a new-month note
    when the readings crossed into a new month -- both are complete
    top-level explanations, not events competing on size, so they always
    lead. Otherwise every source event and receipt-line cause is ranked
    together by dollar size, largest first. A derived figure's inherited
    parent causes (see DERIVED_FROM) ride along in that same ranked group
    but always trail every cause that carries a dollar amount of its own,
    since (like a grouped cause shown to a parent) they carry none.
    `[Cause("inputs changed")]` when nothing nameable differs."""
    prev_snap, cur_snap = prev.snapshot, cur.snapshot
    calc_note: list[Cause] = []
    if prev_snap.calc_version != cur_snap.calc_version:
        note = CALC_CHANGELOG.get(cur_snap.calc_version, "the rules changed")
        calc_note.append(Cause(
            f"calculation changed (v{prev_snap.calc_version} → v{cur_snap.calc_version}: {note})",
            None,
        ))
    causes: list[Cause] = list(calc_note)
    causes.extend(_source_causes(db, user_id, metric_key, prev_snap, cur_snap))
    new_month: list[Cause] = []
    if (prev_snap.as_of.year, prev_snap.as_of.month) != (cur_snap.as_of.year, cur_snap.as_of.month):
        new_month.append(Cause(f"new month ({cur_snap.as_of:%b})", None))
    else:
        lines = diff_explanations(
            schemas.Explanation.model_validate_json(prev.explain_json),
            schemas.Explanation.model_validate_json(cur.explain_json),
        )
        ordered = sorted(lines, key=lambda c: abs(_line_cause(c).amount), reverse=True)
        inherit = _parent_causes(db, user_id, metric_key, prev, cur, causes, _depth)
        for line in ordered:
            if inherit is not None and line.label == inherit[0]:
                causes.extend(_inherited(c) for c in inherit[1])
            else:
                causes.append(_line_cause(line))
    # Rank every amount-bearing cause (grouped source events + receipt lines)
    # together by size. An inherited parent cause carries no amount of its
    # own (`_inherited` always sets it to None) -- unlike the new-month note
    # and the calc-change note, it is not a complete explanation on its own,
    # just a substitute for a line that already ranked among the others, so
    # it keys below every real amount (never above, the way `None` would
    # sort if treated as infinite) and merely keeps its stable append order
    # among ties.
    rest = causes[len(calc_note):]
    rest.sort(key=lambda c: abs(c.amount) if c.amount is not None else Decimal("-1"), reverse=True)
    causes = calc_note + new_month + rest
    seen: set[str] = set()
    unique = [c for c in causes if not (c.text in seen or seen.add(c.text))]
    return unique or [Cause(_NOTHING_NAMED, None)]


def summarize(label: str, delta: Decimal, since_text: str, causes: list[Cause], *, max_items: int) -> str:
    """One line: "<label> <signed delta> <since>: <cause>; <cause>", cut to
    `max_items` items (a grouped cause counts each of its items)."""
    units = [(i, item) for i, c in enumerate(causes) for item in (c.items or (None,))]
    kept = units[:max_items]
    extra = len(units) - len(kept)
    parts: list[str] = []
    for i, c in enumerate(causes):
        mine = [item for j, item in kept if j == i]
        if not mine:
            continue
        parts.append(f"{c.head}: {', '.join(mine)}" if c.items else c.text)
    body = "; ".join(parts) or "inputs changed"
    if extra > 0:
        body += f" and {extra} more"
    lead = f"{label} " if label else ""
    return f"{lead}{signed_money(delta)} {since_text}: {body}"


def headline(causes: list[Cause]) -> str:
    """Short label for a collapsed history row: the first cause (a group's head,
    a line's short form without its amount, or the text), capitalized, plus " + N more" for the other causes."""
    if not causes:
        return "Inputs changed"
    first = causes[0]
    text = first.head or first.short or first.text
    text = text[:1].upper() + text[1:]
    more = len(causes) - 1
    return f"{text} + {more} more" if more else text


def _history_cause(c: Cause) -> schemas.HistoryCause:
    # A grouped cause's `.amount` is the signed sum of its items, kept only as
    # an internal sort key (see `_group`) -- the public API never carried a
    # grouped cause's total before that key existed, so it stays None here.
    return schemas.HistoryCause(
        text=c.text, amount=None if c.head else c.amount, head=c.head or None,
        items=[schemas.HistoryCauseItem(name=n, amount=a) for n, a in c.rows],
    )


def _local(t: datetime) -> datetime:
    """A stored naive-UTC time in the server's local zone."""
    return t.replace(tzinfo=timezone.utc).astimezone()


def _since_text(prev_taken: datetime, cur_taken: datetime) -> str:
    """"since 7:00 AM" on the same local day, else "since Mon 7:00 AM", in the
    server's local zone (stored times are naive UTC)."""
    prev_local, cur_local = _local(prev_taken), _local(cur_taken)
    fmt = "%-I:%M %p" if prev_local.date() == cur_local.date() else "%a %-I:%M %p"
    return "since " + prev_local.strftime(fmt)


def _causes_or_fallback(
    db: Session, user_id: int, metric_key: str, prev: models.MetricReading, cur: models.MetricReading,
) -> list[Cause]:
    """`explain_change`, degrading to "inputs changed" when a stored receipt or
    sources record is malformed or from an older shape."""
    try:
        return explain_change(db, user_id, metric_key, prev, cur)
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        logger.warning("Change history: unreadable reading for %s, listing without causes", metric_key)
        return [Cause("inputs changed", None)]


def changes_for(
    db: Session, user_id: int, metric_key: str, limit: int,
) -> list[schemas.MetricChangeOut]:
    """Consecutive readings of one figure, newest change first, only where the
    value moved by at least a cent."""
    readings = (
        db.query(models.MetricReading)
        .join(models.MetricSnapshot, models.MetricReading.snapshot_id == models.MetricSnapshot.id)
        .filter(models.MetricSnapshot.user_id == user_id, models.MetricReading.metric_key == metric_key)
        .order_by(models.MetricSnapshot.taken_at.desc(), models.MetricSnapshot.id.desc())
        .all()
    )
    out: list[schemas.MetricChangeOut] = []
    for cur, prev in zip(readings, readings[1:]):
        if len(out) >= limit:
            break
        old_value, new_value = Decimal(str(prev.value)), Decimal(str(cur.value))
        delta = new_value - old_value
        if abs(delta) < CENT:
            continue
        causes = _causes_or_fallback(db, user_id, metric_key, prev, cur)
        prev_snap, cur_snap = prev.snapshot, cur.snapshot
        out.append(schemas.MetricChangeOut(
            taken_at=cur_snap.taken_at, previous_taken_at=prev_snap.taken_at,
            trigger=cur_snap.trigger, old_value=old_value, new_value=new_value, delta=delta,
            summary=summarize(
                cur.label, delta, _since_text(prev_snap.taken_at, cur_snap.taken_at), causes, max_items=3,
            ),
            headline=headline(causes),
            causes=[_history_cause(c) for c in causes],
            calc_changed=prev_snap.calc_version != cur_snap.calc_version,
        ))
    return out


def statement_headline(causes: list[Cause]) -> str:
    """The collapsed-row label for a statement row: named source events when
    there are any, else the receipt lines."""
    events = [c for c in causes if not c.short]
    return headline(events or causes)


def _statement_math(prev: models.MetricReading, cur: models.MetricReading) -> list[schemas.HistoryMathLine]:
    """Before/after receipt lines, `[]` when a stored receipt cannot be read."""
    try:
        return math_lines(
            schemas.Explanation.model_validate_json(prev.explain_json),
            schemas.Explanation.model_validate_json(cur.explain_json),
        )
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        return []


def statement_for(
    db: Session, user_id: int, newest: models.MetricReading, max_days: int,
) -> schemas.HistoryStatementOut:
    """The figure's changes as a statement: newest first, grouped by local day,
    each row with the balance before and after, its source events and the
    receipt math. `max_days` counts days that had a change; `has_more` says a
    further day exists. The period runs from the oldest shown change."""
    metric_key = newest.metric_key
    readings = (
        db.query(models.MetricReading)
        .join(models.MetricSnapshot, models.MetricReading.snapshot_id == models.MetricSnapshot.id)
        .filter(models.MetricSnapshot.user_id == user_id, models.MetricReading.metric_key == metric_key)
        .order_by(models.MetricSnapshot.taken_at.desc(), models.MetricSnapshot.id.desc())
        .all()
    )
    days: list[schemas.HistoryStatementDay] = []
    has_more = False
    for cur, prev in zip(readings, readings[1:]):
        old_value, new_value = Decimal(str(prev.value)), Decimal(str(cur.value))
        delta = new_value - old_value
        if abs(delta) < CENT:
            continue
        day = _local(cur.snapshot.taken_at).date()
        if not days or days[-1].day != day:
            if len(days) >= max_days:
                has_more = True
                break
            days.append(schemas.HistoryStatementDay(day=day, delta=Decimal("0"), rows=[]))
        causes = _causes_or_fallback(db, user_id, metric_key, prev, cur)
        days[-1].rows.append(schemas.HistoryStatementRow(
            taken_at=cur.snapshot.taken_at, delta=delta, old_value=old_value, new_value=new_value,
            headline=statement_headline(causes),
            events=[_history_cause(c) for c in causes if not c.short and c.text != _NOTHING_NAMED],
            math=_statement_math(prev, cur),
        ))
        days[-1].delta += delta
    shown = [row for d in days for row in d.rows]
    oldest = shown[-1] if shown else None
    return schemas.HistoryStatementOut(
        metric_key=metric_key, label=newest.label, current_value=Decimal(str(newest.value)),
        current_taken_at=newest.snapshot.taken_at, period_delta=shown[0].new_value - oldest.old_value if oldest else None,
        period_from=oldest.old_value if oldest else None,
        period_since=oldest.taken_at if oldest else None,
        days=days, has_more=has_more,
    )


# ── The daily email's "since last email" lines ───────────────────────────────

def since_last_email(
    db: Session, user: models.User, readings: list[MetricReadingData],
) -> dict[str, str]:
    """Metric key -> "<signed amount> since last email" for each figure that
    moved (by a cent or more) since the last "email" snapshot; `{}` when there
    is none. The line has no leading label: the email prints it under the
    figure's own, and names no cause."""
    previous = latest_snapshot(db, user.id, "email")
    if previous is None:
        return {}
    before = {r.metric_key: r for r in previous.readings}
    out: dict[str, str] = {}
    for reading in readings:
        prev = before.get(reading.key)
        if prev is None:
            continue
        try:
            delta = reading.value - Decimal(str(prev.value))
            if abs(delta) < CENT:
                continue
            out[reading.key] = f"{signed_money(delta)} since last email"
        except Exception:  # noqa: BLE001 -- one bad stored reading drops only its own line
            logger.exception("Change history: no since-last-email line for %s", reading.key)
    return out


@dataclass(frozen=True)
class EmailChange:
    """One figure that moved since the last email, with what moved it."""
    key: str
    label: str
    delta: Decimal
    causes: list[Cause]
    old_value: Decimal | None = None
    new_value: Decimal | None = None
    math: tuple[schemas.HistoryMathLine, ...] = ()


def _transient_reading(
    user_id: int, reading: MetricReadingData, sources_json: str, as_of: date, taken_at: datetime,
) -> models.MetricReading:
    """The reading as it would be stored, without adding it to any session, so
    `explain_change` can compare it with a stored one before the email goes."""
    snapshot = models.MetricSnapshot(
        user_id=user_id, taken_at=taken_at, trigger="email", calc_version=CALC_VERSION,
        as_of=as_of, sources_json=sources_json,
    )
    row = models.MetricReading(
        metric_key=reading.key, label=reading.label, value=reading.value,
        explain_json=reading.explain.model_dump_json(),
    )
    row.snapshot = snapshot
    return row


def _ancestor_key(key: str, labels: dict[str, str]) -> str | None:
    """Key of the nearest figure up the DERIVED_FROM chain that is also listed."""
    parent = DERIVED_FROM.get(key)
    for _ in range(_MAX_INHERIT_DEPTH):
        if parent is None:
            return None
        if parent in labels:
            return parent
        parent = DERIVED_FROM.get(parent)
    return None


# The last row of a derived figure's receipt: the parent's lines explain the
# parent's change, and the figure is only a share of it, so this row carries
# the rest and the receipt adds up to the figure's own change.
ADJUST_LABEL: dict[str, str] = {
    "spendable_week": "This week's share",
    "spendable_today": "Today's share",
    "safety_margin_week": "This week's share",
    "safety_margin_today": "Today's share",
}


def _close_math(
    lines: tuple[schemas.HistoryMathLine, ...], key: str, delta: Decimal, *, derived: bool,
) -> tuple[schemas.HistoryMathLine, ...]:
    """`lines` made to add up exactly to `delta`: a parent-sourced receipt
    gets one share row for the remainder (when it is a cent or more); any
    receipt that still does not add up is `()`, never a wrong one."""
    def total(ls: tuple[schemas.HistoryMathLine, ...]) -> Decimal:
        return sum(((m.new or Decimal(0)) - (m.old or Decimal(0)) for m in ls), Decimal(0))

    remainder = delta - total(lines)
    if derived and key in ADJUST_LABEL and abs(remainder) >= CENT:
        lines = (*lines, schemas.HistoryMathLine(
            label=ADJUST_LABEL[key], old=Decimal(0), new=remainder, parts=[]))
    remainder = delta - total(lines)
    if lines and 0 < abs(remainder) < CENT:
        # Sub-cent rounding dust: fold it into the last line so the receipt is kept.
        last = lines[-1]
        lines = (*lines[:-1], last.model_copy(update={"new": (last.new or Decimal(0)) + remainder}))
    return lines if total(lines) == delta else ()


def _receipt_sources(
    prev: models.MetricReading, reading: MetricReadingData, readings: list[MetricReadingData],
) -> tuple[models.MetricReading, schemas.Explanation, bool]:
    """(stored reading, live Explanation, from a parent) a since-last-email
    receipt is diffed from. A figure derived from a parent (see DERIVED_FROM)
    has only a thin divide skeleton of its own -- the parent's Explanation
    carries the real itemized lines, so when a parent is resolvable the
    receipt comes from the parent's old and new readings, the same
    substitution `_parent_causes` makes for causes."""
    parent_key = DERIVED_FROM.get(reading.key)
    if parent_key is not None:
        prev_parent = _reading_of(prev.snapshot, parent_key)
        parent_reading = next((r for r in readings if r.key == parent_key), None)
        if prev_parent is not None and parent_reading is not None:
            return prev_parent, parent_reading.explain, True
    return prev, reading.explain, False


FORMAT_CHANGED = (
    "The breakdown for this number changed format today; from the next email each change is itemized."
)


def _format_changed(old_source: models.MetricReading, new_explain: schemas.Explanation) -> bool:
    """True when rows were swapped rather than moved: every receipt line of the
    diff is one-sided (added or removed) and there are at least two of them
    (e.g. a single low-point row replaced by a ladder, with the card-bill rows
    below it unchanged). A diff of that kind would only list every row as added
    or removed, so the email says the format changed instead. One added row, or
    any line whose amount merely moved, is an ordinary change."""
    try:
        lines = math_lines(schemas.Explanation.model_validate_json(old_source.explain_json), new_explain)
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        return False
    return len(lines) >= 2 and all(m.old is None or m.new is None for m in lines)


def _receipt_math(
    prev: models.MetricReading, reading: MetricReadingData, readings: list[MetricReadingData],
    delta: Decimal,
) -> tuple[schemas.HistoryMathLine, ...]:
    """Before/after receipt lines for a since-last-email change, from
    `_receipt_sources` (`math_lines` only ever needs the two Explanation
    trees). `()` when a stored receipt cannot be read, does not add up to
    `delta` (a missing parent reading falls back to the figure's own tree,
    which is then checked the same way), or the breakdown changed format."""
    old_source, new_explain, from_parent = _receipt_sources(prev, reading, readings)
    if _format_changed(old_source, new_explain):
        return ()
    try:
        lines = tuple(math_lines(schemas.Explanation.model_validate_json(old_source.explain_json), new_explain))
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        return ()
    return _close_math(lines, reading.key, delta, derived=from_parent)


def _email_causes(
    causes: list[Cause], prev: models.MetricReading, changed_format: bool,
) -> list[Cause]:
    """The causes the email shows: a calculation change as a short line (the
    long changelog sentence stays in the app's history popup), and, when the
    breakdown changed format, just that one line after it instead of every row
    as added or removed."""
    cur_version = CALC_VERSION
    out: list[Cause] = []
    for c in causes:
        if c.text.startswith("calculation changed ("):
            out.append(Cause(f"Calculation updated (v{prev.snapshot.calc_version} → v{cur_version})", None))
        elif not changed_format:
            out.append(c)
    if changed_format:
        out.append(Cause(FORMAT_CHANGED, None))
    return out


def explain_since_last_email(
    db: Session, user: models.User, readings: list[MetricReadingData], *,
    keys: tuple[str, ...] | None = None, as_of: date | None = None,
    receipt_keys: frozenset[str] = frozenset(),
) -> list[EmailChange]:
    """What moved each figure (by a cent or more) since the last "email"
    snapshot, in the order of `readings`; `[]` when there is none. `keys`
    limits it to the figures the email shows. A figure whose parent (see
    DERIVED_FROM) is also listed gets one cause pointing at the parent,
    unless its key is in `receipt_keys`: that figure keeps its own causes
    and also carries its old/new value and receipt math (the email's "full
    receipt" view), instead of the usual `None`/`None`/`()` defaults."""
    previous = latest_snapshot(db, user.id, "email")
    if previous is None:
        return []
    as_of = as_of or date.today()
    taken_at = datetime.now(timezone.utc).replace(tzinfo=None)
    sources_json = json.dumps(collect_sources(db, user, as_of), sort_keys=True)
    before = {r.metric_key: r for r in previous.readings}
    moved: list[tuple[MetricReadingData, Decimal, list[Cause], Decimal, tuple[schemas.HistoryMathLine, ...]]] = []
    for reading in readings:
        prev = before.get(reading.key)
        if prev is None or (keys is not None and reading.key not in keys):
            continue
        try:
            old_value = Decimal(str(prev.value))
            delta = reading.value - old_value
            if abs(delta) < CENT:
                continue
            cur = _transient_reading(user.id, reading, sources_json, as_of, taken_at)
            causes = _causes_or_fallback(db, user.id, reading.key, prev, cur)
            math = _receipt_math(prev, reading, readings, delta) if reading.key in receipt_keys else ()
            old_source, new_explain, _ = _receipt_sources(prev, reading, readings)
            causes = _email_causes(causes, prev, _format_changed(old_source, new_explain))
            moved.append((reading, delta, causes, old_value, math))
        except Exception:  # noqa: BLE001 -- one bad stored reading drops only its own entry
            logger.exception("Change history: no since-last-email changes for %s", reading.key)
    labels = {r.key: r.label for r, _, _, _, _ in moved}
    out: list[EmailChange] = []
    for reading, delta, causes, old_value, math in moved:
        is_receipt = reading.key in receipt_keys
        if not is_receipt:
            parent = _ancestor_key(reading.key, labels)
            if parent is not None:
                causes = [Cause(f"Same causes as {labels[parent]}", None, parent_key=parent)]
        out.append(EmailChange(
            reading.key, reading.label, delta, causes,
            old_value=old_value if is_receipt else None,
            new_value=reading.value if is_receipt else None,
            math=math if is_receipt else (),
        ))
    return out
