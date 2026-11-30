"""The read-only audit against realistic, non-empty data built through the real API.

School saves below reproduce what the pre-fix editor sent (the variant picked from the
previous dish's yield), so the backend stores genuine change requests as in production.
"""

import os

from bson import ObjectId
from pymongo import MongoClient

from app.scripts.audit_school_dish_replacements import (
    CANDIDATE,
    CONFIRMED,
    PROBABLE,
    ReadOnlyCollection,
    ReadOnlyDatabase,
    audit,
    historical_pick,
)
from tests.test_school_dish_replacement_portion import (
    CASSEROLE_VARIANTS,
    SERVICE_DATE,
    _group_11_14,
    _patch,
    _publish,
    _template_item,
    create_confirmed_card,
    csrf_headers,
    login,
)

COLLECTIONS = [
    "weekly_menus",
    "menu_change_requests",
    "menu_requirements",
    "dish_card_versions",
    "dish_cards",
    "schools",
]


def _database():
    return MongoClient(os.environ["MONGO_URI"], tz_aware=True)[os.environ["MONGO_DB"]]


def _snapshot(database) -> dict:
    return {name: list(database[name].find().sort("_id", 1)) for name in COLLECTIONS}


def _replace(item: dict, card_id: str, version_id: str, name: str, yield_amount: str, variant):
    item.update(
        dish_card_id=card_id,
        dish_card_version_id=version_id,
        recipe_card_number=None,
        name=name,
        allergen_codes=[],
    )
    item["portions"][0].update(
        yield_amount=yield_amount,
        dish_card_portion_variant_id=variant,
        calculated_from=None,
        nutrition={},
    )


def test_historical_algorithm_is_replayed_exactly() -> None:
    variants = [
        {"id": "c-120", "age_group": None, "portion_grams": "100", "output_grams": "120"},
        {"id": "c-170", "age_group": None, "portion_grams": "150", "output_grams": "170"},
        {"id": "a-11", "age_group": "11-14", "portion_grams": "200", "output_grams": "200"},
    ]
    assert historical_pick("150", "11-14", variants) == (variants[1], "portion_grams_match")
    assert historical_pick("120", "11-14", variants) == (variants[0], "output_match")
    assert historical_pick("999", "11-14", variants) == (variants[2], "age_group_fallback")
    assert historical_pick("", "6-11", variants) == (variants[0], "first_variant_fallback")
    assert historical_pick("0", "6-11", variants) == (variants[0], "first_variant_fallback")


def test_audit_classifies_realistic_school_copies_without_writing(seeded_client) -> None:
    client, identities = seeded_client
    login(client, identities.admin.username, identities.admin_password)

    soup_id, _, soup, _ = create_confirmed_card(
        client, card_number="SOUP-A", name="Суп", variants=[("150", "150")]
    )
    tea_id, _, tea, _ = create_confirmed_card(
        client, card_number="TEA-A", name="Чай", variants=[("100", "100")]
    )
    casserole_id, casserole_version, casserole, _ = create_confirmed_card(
        client,
        card_number="CAS-A",
        name="Запіканка рисова з ягідним кюлі",
        variants=CASSEROLE_VARIANTS,
    )
    uzvar_id, uzvar_version, uzvar, _ = create_confirmed_card(
        client,
        card_number="UZV-A",
        name="Узвар із суміші сухофруктів",
        variants=[("100", "100"), ("150", "150"), ("180", "180"), ("200", "200")],
    )
    # Age-specific card: an old yield of 150 matched the 6-11 variant for the 11-14 portion.
    age_card = client.post(
        "/api/v1/recipes/dish-cards",
        json={"card_number": "CUT-A", "name": "Котлета"},
        headers=csrf_headers(client),
    ).json()
    ingredient = client.post(
        "/api/v1/recipes/ingredients",
        json={"name": "Фарш", "unit": "g"},
        headers=csrf_headers(client),
    ).json()
    age_variants = {"6-11": str(ObjectId()), "11-14": str(ObjectId())}
    age_version = client.post(
        f"/api/v1/recipes/dish-cards/{age_card['id']}/versions",
        json={
            "portion_variants": [
                {
                    "id": age_variants["6-11"],
                    "age_group": "6-11",
                    "portion_grams": "150",
                    "output_grams": "150",
                    "nutrition": {"kcal": "150"},
                },
                {
                    "id": age_variants["11-14"],
                    "age_group": "11-14",
                    "portion_grams": "200",
                    "output_grams": "200",
                    "nutrition": {"kcal": "200"},
                },
            ],
            "ingredient_amounts": [
                {
                    "ingredient_id": ingredient["id"],
                    "ingredient_name_snapshot": "Фарш",
                    "gross_amount": "10",
                    "net_amount": "10",
                    "unit": "g",
                    "portion_variant_id": variant_id,
                }
                for variant_id in age_variants.values()
            ],
        },
        headers=csrf_headers(client),
    ).json()
    client.post(
        f"/api/v1/recipes/dish-card-versions/{age_version['id']}/confirm",
        headers=csrf_headers(client),
    )

    monday_items = [
        _template_item(1, soup_id, "Суп", "150", soup["150"]),
        _template_item(2, tea_id, "Чай", "100", tea["100"]),
        _template_item(3, soup_id, "Суп", "150", soup["150"]),
        _template_item(4, tea_id, "Чай", "100", tea["100"]),
        _template_item(5, tea_id, "Чай незмінний", "100", tea["100"]),
    ]
    published = _publish(
        client,
        identities,
        [
            {"weekday": "monday", "date": SERVICE_DATE, "items": monday_items},
            {
                "weekday": "tuesday",
                "date": "2026-07-07",
                "items": [_template_item(1, soup_id, "Суп", "150", soup["150"])],
            },
        ],
        [str(identities.own_school.id), str(identities.other_school.id)],
    )
    own_menu_id = published["copies"][str(identities.own_school.id)]
    other_menu_id = published["copies"][str(identities.other_school.id)]

    # Admin edit of another school's copy: no school-user history is recorded.
    other = client.get(f"/api/v1/menus/weekly/{other_menu_id}").json()
    _replace(
        other["days"][0]["items"][0],
        casserole_id,
        casserole_version,
        "Запіканка рисова з ягідним кюлі",
        "270",
        casserole["270"],
    )
    assert _patch(client, other).status_code == 200

    login(client, identities.school_user.username, identities.school_user_password)
    menu = client.get(f"/api/v1/menus/weekly/{own_menu_id}").json()
    monday = menu["days"][0]
    group = _group_11_14(identities)
    servings = [{"school_group_id": str(group.id), "age_group": "11-14", "children_count": 12}]
    for item in monday["items"]:
        item["servings"] = servings
    items = monday["items"]
    # What the pre-fix editor saved:
    _replace(
        items[0],
        casserole_id,
        casserole_version,
        "Запіканка рисова з ягідним кюлі",
        "170",
        casserole["170"],
    )  # noqa: E501
    _replace(items[1], uzvar_id, uzvar_version, "Узвар із суміші сухофруктів", "100", uzvar["100"])
    _replace(items[2], age_card["id"], age_version["id"], "Котлета", "150", age_variants["6-11"])
    # What the fixed editor saves: the operator entered 200 explicitly.
    _replace(items[3], uzvar_id, uzvar_version, "Узвар із суміші сухофруктів", "200", uzvar["200"])
    # A school-added dish: the pre-fix editor started from an empty output -> variants[0].
    items.append(
        {
            "position": 6,
            "kind": "dish_card",
            "dish_card_id": casserole_id,
            "dish_card_version_id": casserole_version,
            "name": "Запіканка рисова з ягідним кюлі",
            "allergen_codes": [],
            "portions": [
                {
                    "age_group": "11-14",
                    "yield_amount": "120",
                    "dish_card_portion_variant_id": casserole["120"],
                    "nutrition": {},
                }
            ],
            "servings": servings,
            "is_school_added": True,
            "is_school_customized": False,
        }
    )
    saved = _patch(client, menu)
    assert saved.status_code == 200, saved.text
    requirement = client.post(
        "/api/v1/menu-requirements/generate",
        json={"weekly_menu_id": own_menu_id, "weekday": "monday", "service_date": SERVICE_DATE},
        headers=csrf_headers(client),
    )
    assert requirement.status_code == 200, requirement.text
    requirement_ids = {item["id"] for item in requirement.json()["items"]}

    # Legacy inconsistency written by the old import/edit semantics: 150 shown, 170 computed.
    database = _database()
    document = database["weekly_menus"].find_one({"_id": ObjectId(own_menu_id)})
    tuesday_item = document["days"][1]["items"][0]
    tuesday_item.update(
        dish_card_id=ObjectId(casserole_id),
        dish_card_version_id=ObjectId(casserole_version),
        name="Запіканка рисова з ягідним кюлі",
        is_school_customized=True,
    )
    tuesday_item["portions"][0].update(
        yield_amount="150", dish_card_portion_variant_id=ObjectId(casserole["170"])
    )
    database["weekly_menus"].replace_one({"_id": document["_id"]}, document)

    before = _snapshot(database)
    findings = audit(ReadOnlyDatabase(database))
    assert _snapshot(database) == before, "the audit must not write"

    by_key = {(f.menu_id, f.weekday, f.dish, f.saved_yield): f for f in findings}
    assert len(findings) == 6, [(f.category, f.dish, f.saved_yield) for f in findings]

    casserole_pick = by_key[(own_menu_id, "monday", "Запіканка рисова з ягідним кюлі", "170")]
    assert (casserole_pick.category, casserole_pick.confidence, casserole_pick.reason) == (
        PROBABLE,
        "high",
        "portion_grams_match",
    )
    assert casserole_pick.school_name == "Own School"
    assert casserole_pick.service_date == SERVICE_DATE
    assert casserole_pick.age_group == "11-14"
    assert casserole_pick.previous_yield == "150"
    assert (casserole_pick.variant_portion_grams, casserole_pick.variant_output_grams) == (
        "150",
        "170",
    )
    assert set(casserole_pick.requirement_ids) <= requirement_ids
    assert casserole_pick.requirement_ids

    uzvar_pick = by_key[(own_menu_id, "monday", "Узвар із суміші сухофруктів", "100")]
    assert (uzvar_pick.category, uzvar_pick.confidence, uzvar_pick.reason) == (
        PROBABLE,
        "high",
        "output_match",
    )
    cutlet = by_key[(own_menu_id, "monday", "Котлета", "150")]
    assert (cutlet.category, cutlet.reason, cutlet.variant_output_grams) == (
        PROBABLE,
        "output_match",
        "150",
    )
    added = by_key[(own_menu_id, "monday", "Запіканка рисова з ягідним кюлі", "120")]
    assert (added.category, added.confidence, added.reason, added.previous_yield) == (
        PROBABLE,
        "medium",
        "first_variant_fallback",
        "",
    )
    legacy = by_key[(own_menu_id, "tuesday", "Запіканка рисова з ягідним кюлі", "150")]
    assert (legacy.category, legacy.reason, legacy.variant_output_grams) == (
        CONFIRMED,
        "saved_yield_differs_from_variant_output",
        "170",
    )
    admin_edit = by_key[(other_menu_id, "monday", "Запіканка рисова з ягідним кюлі", "270")]
    assert (admin_edit.category, admin_edit.confidence, admin_edit.school_name) == (
        CANDIDATE,
        "low",
        "Other School",
    )
    # The explicit 200 and the untouched template dishes are not reported.
    assert (own_menu_id, "monday", "Узвар із суміші сухофруктів", "200") not in by_key
    assert not any(f.dish in {"Суп", "Чай", "Чай незмінний"} for f in findings)

    school_only = audit(ReadOnlyDatabase(database), school_id=identities.other_school.id)
    assert [f.menu_id for f in school_only] == [other_menu_id]


def test_read_only_wrapper_exposes_no_write_methods() -> None:
    collection = ReadOnlyCollection(_database()["weekly_menus"])
    for method in (
        "insert_one",
        "insert_many",
        "update_one",
        "update_many",
        "replace_one",
        "delete_one",
        "delete_many",
        "find_one_and_update",
        "bulk_write",
        "aggregate",
        "drop",
    ):
        assert not hasattr(collection, method)
