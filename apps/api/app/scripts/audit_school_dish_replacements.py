"""READ-ONLY audit of school dish replacements whose technical-card variant was auto-selected.

Until the fix, the school daily-menu editor picked the variant of a NEW technical card from
the PREVIOUS dish's yield (``findPortionVariant``): the first variant whose output OR portion
grams equalled the old yield, else the first variant of the portion's age group, else
``variants[0]``. The chosen output then replaced the yield (e.g. 150 -> casserole 150/170).

Run (uses MONGO_URI / MONGO_DB from the project settings / .env):

    uv run python -m app.scripts.audit_school_dish_replacements [--school-id ID]
        [--date-from YYYY-MM-DD] [--date-to YYYY-MM-DD] [--json]

The script only issues ``find`` queries through a read-only wrapper; it never writes.

Stored schema this relies on (verified against Beanie serialisation):
- top-level documents use ``_id``; embedded menu items and portion variants use ``id``;
- ``output_grams`` / ``portion_grams`` are Decimal128; menu yields are strings;
- dates (``starts_on``, ``days.date``) are UTC datetimes;
- ``menu_change_requests.changes[].before_value/after_value`` are JSON dumps (IDs as strings),
  while ``days_snapshot`` keeps native ObjectIds. Change requests exist only for saves made
  by school users; admin edits of school copies leave no history.

Categories:
- confirmed_inconsistency: stored data is internally inconsistent whatever the intent
  (exact variant whose output differs from the saved yield, or a dangling reference);
- probable_auto_pick: a change request proves the replacement and the old algorithm,
  replayed on the previous yield, yields exactly the stored variant while the safe rule
  would not have chosen it (confidence high for replaced template dishes, whose output was
  read-only, medium for school-added items, whose output the operator could still edit);
- candidate_review: the current state looks like an automatic pick (school-added or
  customized dish, exact variant of an ambiguous card) but no school-user history exists
  (e.g. an admin edited the school copy). When history exists and replaying the old algorithm
  does NOT give the stored variant, the output was chosen explicitly and nothing is reported.
"""

import argparse
import json
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from bson import Decimal128, ObjectId
from pymongo import MongoClient

from app.core.config import get_settings
from app.modules.recipe.models import parse_menu_yield_grams

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
CONFIRMED = "confirmed_inconsistency"
PROBABLE = "probable_auto_pick"
CANDIDATE = "candidate_review"


class ReadOnlyCollection:
    """Exposes only read operations of a pymongo collection."""

    def __init__(self, collection: Any) -> None:
        self._collection = collection

    def find(self, *args: Any, **kwargs: Any) -> Any:
        return self._collection.find(*args, **kwargs)

    def find_one(self, *args: Any, **kwargs: Any) -> Any:
        return self._collection.find_one(*args, **kwargs)


class ReadOnlyDatabase:
    def __init__(self, database: Any) -> None:
        self._database = database

    def __getitem__(self, name: str) -> ReadOnlyCollection:
        return ReadOnlyCollection(self._database[name])


@dataclass
class Finding:
    category: str
    confidence: str
    reason: str
    school_id: str
    school_name: str | None
    menu_id: str
    service_date: str | None
    weekday: str
    day_closed: bool
    item_id: str
    dish: str
    dish_card_version_id: str | None
    age_group: str
    saved_yield: str
    variant_id: str | None
    variant_portion_grams: str | None
    variant_output_grams: str | None
    previous_yield: str | None = None
    change_request_id: str | None = None
    requirement_ids: list[str] = field(default_factory=list)


def grams(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal128):
        return value.to_decimal()
    if isinstance(value, int | float | Decimal):
        return Decimal(str(value))
    return parse_menu_yield_grams(str(value))


def text(value: Any) -> str | None:
    amount = grams(value)
    return None if amount is None else format(amount.normalize(), "f")


def historical_pick(
    previous_yield: str | None, age_group: str, variants: list[dict]
) -> tuple[dict | None, str | None]:
    """Replays the pre-fix ``findPortionVariant`` exactly (array order, one combined pass)."""
    target = grams(previous_yield) if previous_yield else None
    if target:  # JS truthiness: null and 0 skip the yield match
        for variant in variants:
            if grams(variant.get("output_grams")) == target:
                return variant, "output_match"
            if grams(variant.get("portion_grams")) == target:
                return variant, "portion_grams_match"
    for variant in variants:
        if variant.get("age_group") == age_group:
            return variant, "age_group_fallback"
    if variants:
        return variants[0], "first_variant_fallback"
    return None, None


def safe_pick(age_group: str, variants: list[dict]) -> dict | None:
    """The post-fix rule: unique age-group variant, else the only variant, else none."""
    same_age = [variant for variant in variants if variant.get("age_group") == age_group]
    if len(same_age) == 1:
        return same_age[0]
    if len(variants) == 1:
        return variants[0]
    return None


def service_date(menu: dict, day: dict) -> date | None:
    value = day.get("date")
    if isinstance(value, datetime):
        return value.astimezone(UTC).date()
    starts_on = menu.get("starts_on")
    if isinstance(starts_on, datetime) and day.get("weekday") in WEEKDAYS:
        return starts_on.astimezone(UTC).date() + timedelta(WEEKDAYS.index(day["weekday"]))
    return None


def _replacement_evidence(db: ReadOnlyDatabase, menu_ids: list[ObjectId]) -> dict:
    """(menu_id, weekday, item_id) -> latest replacement evidence from school-user saves."""
    evidence: dict[tuple, dict] = {}
    requests = (
        db["menu_change_requests"]
        .find(
            {"menu_id": {"$in": menu_ids}},
            {"menu_id": 1, "created_at": 1, "changes": 1},
        )
        .sort("created_at", 1)
    )
    for request in requests:
        by_item: dict[tuple, dict[str, dict]] = {}
        for change in request.get("changes", []):
            key = (request["menu_id"], change["weekday"], str(change["item_id"]))
            by_item.setdefault(key, {})[change["field"]] = change
        for key, fields in by_item.items():
            card_change = fields.get("dish_card_id")
            if card_change is not None and card_change.get("after_value"):
                before = {
                    portion.get("age_group"): portion.get("yield_amount")
                    for portion in (fields.get("portions", {}).get("before_value") or [])
                }
                evidence[key] = {
                    "kind": "replaced",
                    "request_id": str(request["_id"]),
                    "dish_card_id": str(card_change["after_value"]),
                    "previous_yields": before,
                    "portions_changed": "portions" in fields,
                    "edited_after": False,
                }
            elif "item_added" in fields:
                evidence[key] = {
                    "kind": "added",
                    "request_id": str(request["_id"]),
                    "dish_card_id": None,
                    "previous_yields": {},
                    "portions_changed": True,
                    "edited_after": False,
                }
            elif "portions" in fields and key in evidence:
                # The operator changed the output afterwards: the pick is no longer automatic.
                evidence[key]["edited_after"] = True
    return evidence


def _requirements(db: ReadOnlyDatabase, menu_ids: list[ObjectId]) -> dict:
    found: dict[tuple, list[str]] = {}
    for requirement in db["menu_requirements"].find(
        {"weekly_menu_id": {"$in": menu_ids}},
        {"weekly_menu_id": 1, "weekday": 1, "dishes.menu_item_id": 1},
    ):
        for dish in requirement.get("dishes", []):
            key = (requirement["weekly_menu_id"], requirement["weekday"], str(dish["menu_item_id"]))
            found.setdefault(key, []).append(str(requirement["_id"]))
    return found


def audit(
    db: ReadOnlyDatabase,
    *,
    school_id: ObjectId | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> list[Finding]:
    query: dict[str, Any] = {"school_id": school_id} if school_id else {"school_id": {"$ne": None}}
    query["$or"] = [
        {"days.items.is_school_added": True},
        {"days.items.is_school_customized": True},
    ]
    menus = list(db["weekly_menus"].find(query))
    if not menus:
        return []
    menu_ids = [menu["_id"] for menu in menus]
    schools = {
        school["_id"]: school.get("name")
        for school in db["schools"].find(
            {"_id": {"$in": list({menu["school_id"] for menu in menus})}}, {"name": 1}
        )
    }
    version_ids = {
        item["dish_card_version_id"]
        for menu in menus
        for day in menu.get("days", [])
        for item in day.get("items", [])
        if item.get("dish_card_version_id") is not None
    }
    versions = {
        version["_id"]: version
        for version in db["dish_card_versions"].find(
            {"_id": {"$in": list(version_ids)}}, {"portion_variants": 1}
        )
    }
    evidence = _replacement_evidence(db, menu_ids)
    requirements = _requirements(db, menu_ids)

    findings: list[Finding] = []
    for menu in menus:
        for day in menu.get("days", []):
            day_date = service_date(menu, day)
            if (date_from and day_date and day_date < date_from) or (
                date_to and day_date and day_date > date_to
            ):
                continue
            for item in day.get("items", []):
                findings.extend(
                    _audit_item(
                        menu,
                        day,
                        day_date,
                        item,
                        versions.get(item.get("dish_card_version_id")),
                        evidence.get((menu["_id"], day["weekday"], str(item.get("id")))),
                        requirements.get((menu["_id"], day["weekday"], str(item.get("id"))), []),
                        schools.get(menu["school_id"]),
                    )
                )
    return findings


def _audit_item(
    menu: dict,
    day: dict,
    day_date: date | None,
    item: dict,
    version: dict | None,
    item_evidence: dict | None,
    requirement_ids: list[str],
    school_name: str | None,
) -> Iterator[Finding]:
    school_added = bool(item.get("is_school_added"))
    if item.get("kind") != "dish_card" or not (school_added or item.get("is_school_customized")):
        return
    variants = (version or {}).get("portion_variants", [])
    by_id = {str(variant.get("id")): variant for variant in variants}

    for portion in item.get("portions", []):
        variant_id = portion.get("dish_card_portion_variant_id")
        source = portion.get("calculated_from") or {}
        variant = by_id.get(str(variant_id)) if variant_id is not None else None
        base = {
            "school_id": str(menu["school_id"]),
            "school_name": school_name,
            "menu_id": str(menu["_id"]),
            "service_date": day_date.isoformat() if day_date else None,
            "weekday": day["weekday"],
            "day_closed": day.get("closed_at") is not None,
            "item_id": str(item.get("id")),
            "dish": item.get("name", ""),
            "dish_card_version_id": (
                str(item["dish_card_version_id"]) if item.get("dish_card_version_id") else None
            ),
            "age_group": portion.get("age_group", ""),
            "saved_yield": portion.get("yield_amount", ""),
            "variant_id": str(variant_id) if variant_id is not None else None,
            "variant_portion_grams": text(variant.get("portion_grams")) if variant else None,
            "variant_output_grams": text(variant.get("output_grams")) if variant else None,
            "requirement_ids": sorted(set(requirement_ids)),
        }

        if (
            version is None
            or (variant_id is not None and variant is None)
            or (source and str(source.get("portion_variant_id")) not in by_id)
        ):
            yield Finding(CONFIRMED, "high", "dangling_variant_reference", **base)
            continue
        if variant is None:
            continue  # scaled or unresolved portions carry no automatic variant pick
        if grams(portion.get("yield_amount")) != grams(variant.get("output_grams")):
            yield Finding(CONFIRMED, "high", "saved_yield_differs_from_variant_output", **base)
            continue

        new_rule = safe_pick(portion.get("age_group", ""), variants)
        if new_rule is not None and str(new_rule.get("id")) == str(variant_id):
            continue  # the post-fix rule would choose the same variant

        if item_evidence and item_evidence["edited_after"]:
            continue
        if item_evidence and (
            item_evidence["dish_card_id"] in (None, str(item.get("dish_card_id")))
        ):
            if item_evidence["kind"] == "added":
                previous_yield = ""  # new school items started with an empty output
            elif item_evidence["portions_changed"]:
                previous_yield = item_evidence["previous_yields"].get(portion.get("age_group"), "")
            else:
                previous_yield = portion.get("yield_amount", "")
            picked, reason = historical_pick(previous_yield, portion.get("age_group", ""), variants)
            if picked is not None and str(picked.get("id")) == str(variant_id):
                yield Finding(
                    PROBABLE,
                    "medium" if school_added else "high",
                    reason or "unknown",
                    previous_yield=previous_yield,
                    change_request_id=item_evidence["request_id"],
                    **base,
                )
            # Otherwise the history contradicts an automatic pick (an explicit choice).
            continue

        yield Finding(CANDIDATE, "low", "ambiguous_variant_without_history", **base)


def _print_table(findings: Iterable[Finding]) -> None:
    columns = [
        ("category", 24),
        ("confidence", 6),
        ("school_name", 28),
        ("menu_id", 24),
        ("service_date", 10),
        ("dish", 32),
        ("age_group", 5),
        ("saved_yield", 8),
        ("variant_output_grams", 6),
        ("previous_yield", 8),
        ("reason", 30),
    ]
    print(" | ".join(name[:width].ljust(width) for name, width in columns))
    for finding in findings:
        row = asdict(finding)
        print(" | ".join(str(row[name] or "")[:width].ljust(width) for name, width in columns))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Read-only audit of auto-selected technical-card variants in school menus"
    )
    parser.add_argument("--school-id", type=ObjectId)
    parser.add_argument("--date-from", type=date.fromisoformat)
    parser.add_argument("--date-to", type=date.fromisoformat)
    parser.add_argument("--json", action="store_true", help="print JSON lines")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    settings = get_settings()
    client: MongoClient = MongoClient(settings.mongo_uri, tz_aware=True)
    try:
        findings = audit(
            ReadOnlyDatabase(client[settings.mongo_db]),
            school_id=args.school_id,
            date_from=args.date_from,
            date_to=args.date_to,
        )
    finally:
        client.close()

    if args.json:
        for finding in findings:
            print(json.dumps(asdict(finding), ensure_ascii=False))
    else:
        _print_table(findings)
    counts = {
        category: sum(1 for finding in findings if finding.category == category)
        for category in (CONFIRMED, PROBABLE, CANDIDATE)
    }
    print(f"\nRead-only audit of {settings.mongo_db}: {counts}")


if __name__ == "__main__":
    main()
