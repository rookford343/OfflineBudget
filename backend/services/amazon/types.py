"""Typing Amazon order items: remembered product (ASIN), shipped-elsewhere
(Gifts), keyword rules, then the item's Amazon department. Anything else stays
uncategorized."""
import logging

from sqlalchemy.orm import Session

from backend import models

GIFTS_CATEGORY = "Gifts"

# Seed keyword rules by version: category name -> keywords (substring,
# case-insensitive). A user is seeded each version once (recorded on
# users.amazon_rules_seeded_version), so a rule they delete never comes back.
# Add new defaults as a new version and bump DEFAULT_RULES_VERSION.
_DEFAULT_RULES_BY_VERSION: dict[int, dict[str, tuple[str, ...]]] = {
    1: {
        "Necessities": ("diaper", "wipes", "formula", "baby"),
        "Home": ("paper towel", "toilet paper", "detergent", "trash bag", "dish"),
        "Entertainment": ("book", "kindle edition", "paperback", "hardcover"),
        "Health": ("vitamin", "supplement", "ibuprofen", "bandage"),
        "Pets": ("dog", "cat", "pet"),
    },
    2: {
        "Entertainment": ("toy", "toys", "kids", "building"),
        "Necessities": ("breastfeeding",),
        "Shopping": ("necklace", "jewelry", "chain"),
        "Home": ("storage", "organizer", "outdoor"),
    },
}
DEFAULT_RULES_VERSION = max(_DEFAULT_RULES_BY_VERSION)

# Amazon department (lowercase) -> category name.
_DEPARTMENT_CATEGORIES: dict[str, str] = {
    "kitchen": "Home",
    "health and beauty": "Health",
    "health & personal care": "Health",
    "baby": "Necessities",
    "grocery": "Groceries",
    "pet supplies": "Pets",
    "electronics": "Tech & Devices",
    "computers": "Tech & Devices",
    "cell phones & accessories": "Tech & Devices",
    "books": "Entertainment",
    "toys": "Entertainment",
    "toys & games": "Entertainment",
    "video games": "Entertainment",
    "tools & home improvement": "Home",
    "home & garden": "Home",
    "home improvement": "Home",
    "automotive": "Vehicles",
    "apparel": "Shopping",
    "shoes": "Shopping",
    "sports": "Shopping",
    "office products": "Shopping",
    # Values seen in real exports.
    "toy": "Entertainment",
    "baby product": "Necessities",
    "office product": "Shopping",
    "paperback": "Entertainment",
    "hardcover": "Entertainment",
    "board book": "Entertainment",
    "kindle edition": "Entertainment",
    "lawn & patio": "Home",
    "patio, lawn & garden": "Home",
}


def _category_ids_by_name(db: Session, user_id: int) -> dict[str, int]:
    rows = db.query(models.Category).filter(models.Category.user_id == user_id).all()
    return {c.name: c.id for c in rows}


def assign_types(db: Session, user_id: int, items: list[models.AmazonOrderItem]) -> None:
    """Set item_category_id on items that have none: ASIN memory, then Gifts for
    items shipped elsewhere (when the user has that category), then the longest
    matching keyword rule, then the department default."""
    asin_map = {
        a.asin: a.category_id
        for a in db.query(models.AmazonAsinType).filter(models.AmazonAsinType.user_id == user_id)
    }
    rules = sorted(
        db.query(models.AmazonTypeRule).filter(models.AmazonTypeRule.user_id == user_id).all(),
        key=lambda r: len(r.keyword),
        reverse=True,
    )
    cat_ids = _category_ids_by_name(db, user_id)
    dept_map = {
        dept: cat_ids[name]
        for dept, name in _DEPARTMENT_CATEGORIES.items()
        if name in cat_ids
    }
    gifts_id = cat_ids.get(GIFTS_CATEGORY)
    for item in items:
        if item.item_category_id is not None or item.user_id != user_id:
            continue
        if item.asin and item.asin in asin_map:
            item.item_category_id = asin_map[item.asin]
            continue
        if item.shipped_elsewhere and gifts_id is not None:
            item.item_category_id = gifts_id
            continue
        name = item.product_name.lower()
        rule = next((r for r in rules if r.keyword.lower() in name), None)
        if rule is not None:
            item.item_category_id = rule.category_id
            continue
        if item.department:
            item.item_category_id = dept_map.get(item.department.strip().lower())
    db.flush()


def set_item_type(
    db: Session, user_id: int, item_id: int, category_id: int | None, remember: bool = True
) -> int:
    """Set one item's category; when remembering, also type every item of
    the same product. Raises LookupError for a foreign item or category."""
    item = (
        db.query(models.AmazonOrderItem)
        .filter(models.AmazonOrderItem.id == item_id, models.AmazonOrderItem.user_id == user_id)
        .first()
    )
    if item is None:
        raise LookupError("item not found")
    if category_id is not None:
        owned = (
            db.query(models.Category)
            .filter(models.Category.id == category_id, models.Category.user_id == user_id)
            .first()
        )
        if owned is None:
            raise LookupError("category not found")

    targets = [item]
    if remember and item.asin:
        memo = (
            db.query(models.AmazonAsinType)
            .filter(models.AmazonAsinType.user_id == user_id, models.AmazonAsinType.asin == item.asin)
            .first()
        )
        if category_id is None:
            if memo is not None:
                db.delete(memo)
        elif memo is None:
            db.add(models.AmazonAsinType(user_id=user_id, asin=item.asin, category_id=category_id))
        else:
            memo.category_id = category_id
        targets = (
            db.query(models.AmazonOrderItem)
            .filter(models.AmazonOrderItem.user_id == user_id, models.AmazonOrderItem.asin == item.asin)
            .all()
        )
    changed = 0
    for t in targets:
        if t.item_category_id != category_id:
            t.item_category_id = category_id
            changed += 1
    db.commit()
    return changed


def _rule_candidates(
    db: Session, user_id: int, rule: models.AmazonTypeRule
) -> tuple[list[models.AmazonOrderItem], list[models.AmazonOrderItem]]:
    """(untyped, typed) items whose product name contains the rule's keyword.
    Typed candidates exclude items already in the rule's category and items whose
    ASIN has a remembered user choice."""
    kw = rule.keyword.strip().lower()
    if not kw:
        return [], []
    remembered = {
        a.asin for a in db.query(models.AmazonAsinType).filter(models.AmazonAsinType.user_id == user_id)
    }
    untyped: list[models.AmazonOrderItem] = []
    typed: list[models.AmazonOrderItem] = []
    for it in db.query(models.AmazonOrderItem).filter(models.AmazonOrderItem.user_id == user_id):
        if kw not in it.product_name.lower():
            continue
        if it.item_category_id is None:
            untyped.append(it)
        elif it.item_category_id != rule.category_id and not (it.asin and it.asin in remembered):
            typed.append(it)
    return untyped, typed


def preview_rule(db: Session, user_id: int, rule: models.AmazonTypeRule) -> tuple[int, int]:
    untyped, typed = _rule_candidates(db, user_id, rule)
    return len(untyped), len(typed)


def apply_rule(
    db: Session, user_id: int, rule: models.AmazonTypeRule, include_typed: bool = False
) -> tuple[int, int]:
    """Give the rule's category to matching untyped items (and, when asked, to
    typed ones without a remembered ASIN choice). Returns (matched, changed)."""
    untyped, typed = _rule_candidates(db, user_id, rule)
    targets = untyped + (typed if include_typed else [])
    changed = 0
    for it in targets:
        if it.item_category_id != rule.category_id:
            it.item_category_id = rule.category_id
            changed += 1
    db.commit()
    return len(targets), changed


def seed_default_rules(db: Session, user_id: int, since: int | None = None) -> None:
    """Create the default keyword rules (whose category exists) from versions
    newer than `since` -- by default the user's recorded version, 0 if none --
    then record the current version so none is ever seeded twice. A keyword the
    user already has is left alone."""
    user = db.get(models.User, user_id)
    if user is None:
        return
    if since is None:
        since = user.amazon_rules_seeded_version or 0
    cat_ids = _category_ids_by_name(db, user_id)
    existing = {
        r.keyword
        for r in db.query(models.AmazonTypeRule).filter(models.AmazonTypeRule.user_id == user_id)
    }
    for version, by_category in sorted(_DEFAULT_RULES_BY_VERSION.items()):
        if version <= since:
            continue
        for cat_name, keywords in by_category.items():
            if cat_name not in cat_ids:
                continue
            for kw in keywords:
                if kw not in existing:
                    db.add(models.AmazonTypeRule(user_id=user_id, keyword=kw, category_id=cat_ids[cat_name]))
                    existing.add(kw)
    user.amazon_rules_seeded_version = DEFAULT_RULES_VERSION
    db.commit()


logger = logging.getLogger(__name__)


def seed_existing_users(db: Session) -> tuple[int, int]:
    """Startup step: for every user with Amazon imports, add the default rules
    from default-rule versions they haven't been seeded with (never re-adding a
    rule they deleted, never touching one for a keyword they already have),
    then type their UNTYPED items. Typed items are never changed. Idempotent.
    Returns (rules_added, items_typed); logs only those counts."""
    user_ids = [u for (u,) in db.query(models.AmazonImport.user_id).distinct()]
    rules_added = items_typed = 0
    for user_id in sorted(user_ids):
        before = db.query(models.AmazonTypeRule).filter(models.AmazonTypeRule.user_id == user_id).count()
        user = db.get(models.User, user_id)
        # A user with imports but no record got the v1 set at their first import.
        seed_default_rules(db, user_id, since=(user.amazon_rules_seeded_version or 1) if user else 1)
        rules_added += db.query(models.AmazonTypeRule).filter(models.AmazonTypeRule.user_id == user_id).count() - before
        untyped = (
            db.query(models.AmazonOrderItem)
            .filter(models.AmazonOrderItem.user_id == user_id, models.AmazonOrderItem.item_category_id.is_(None))
            .all()
        )
        assign_types(db, user_id, untyped)
        items_typed += sum(1 for it in untyped if it.item_category_id is not None)
        db.commit()
    if rules_added or items_typed:
        logger.info("Amazon default typing: added %d rules, typed %d items", rules_added, items_typed)
    return rules_added, items_typed
