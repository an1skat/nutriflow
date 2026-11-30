"""Regression: a school replacing a dish must save the output the operator entered.

Production incident: replacing a dish in a school copy silently kept the previous dish's
portion (150 -> casserole variant 150/170, 100 -> uzvar variant 100). These tests pin the
backend half of the contract: an explicitly entered output resolves to the matching
technical-card variant, and MenuRequirement generation reflects the saved portion.
"""

import os
from decimal import Decimal

from beanie import PydanticObjectId
from bson import ObjectId
from fastapi.testclient import TestClient
from pymongo import MongoClient

from app.core.config import get_settings
from app.modules.recipe.models import PortionVariant, resolve_portion_variant_by_yield

SERVICE_DATE = "2026-07-06"


def login(client: TestClient, identifier: str, password: str) -> None:
    response = client.post(
        "/api/v1/auth/login",
        json={"identifier": identifier, "password": password},
    )
    assert response.status_code == 204


def csrf_headers(client: TestClient) -> dict[str, str]:
    token = client.cookies.get(get_settings().csrf_cookie_name)
    assert token is not None
    return {"X-CSRF-Token": token}


def create_confirmed_card(
    client: TestClient,
    *,
    card_number: str,
    name: str,
    variants: list[tuple[str, str]],
) -> tuple[str, str, dict[str, str], str]:
    """Create a confirmed card with generic (age_group=None) variants.

    Each variant's ingredient net amount equals output/10 so the requirement row shows
    which variant was used. Returns card id, version id, {output: variant id}, ingredient id.
    """
    ingredient_name = f"Інгредієнт {name}"
    ingredient = client.post(
        "/api/v1/recipes/ingredients",
        json={"name": ingredient_name, "unit": "g"},
        headers=csrf_headers(client),
    )
    assert ingredient.status_code == 201
    ingredient_id = ingredient.json()["id"]

    card = client.post(
        "/api/v1/recipes/dish-cards",
        json={"card_number": card_number, "name": name},
        headers=csrf_headers(client),
    )
    assert card.status_code == 201
    card_id = card.json()["id"]

    variant_ids = {output: str(PydanticObjectId()) for _, output in variants}
    version = client.post(
        f"/api/v1/recipes/dish-cards/{card_id}/versions",
        json={
            "portion_variants": [
                {
                    "id": variant_ids[output],
                    "age_group": None,
                    "portion_grams": portion,
                    "output_grams": output,
                    "nutrition": {"kcal": output, "proteins": "1", "fats": "1", "carbs": "1"},
                }
                for portion, output in variants
            ],
            "ingredient_amounts": [
                {
                    "ingredient_id": ingredient_id,
                    "ingredient_name_snapshot": ingredient_name,
                    "gross_amount": str(Decimal(output) / 10),
                    "net_amount": str(Decimal(output) / 10),
                    "unit": "g",
                    "portion_variant_id": variant_ids[output],
                }
                for _, output in variants
            ],
        },
        headers=csrf_headers(client),
    )
    assert version.status_code == 201
    version_id = version.json()["id"]
    confirm = client.post(
        f"/api/v1/recipes/dish-card-versions/{version_id}/confirm",
        headers=csrf_headers(client),
    )
    assert confirm.status_code == 200
    return card_id, version_id, variant_ids, ingredient_id


def test_explicit_output_beats_stale_preferred_variant() -> None:
    variants = [
        PortionVariant(portion_grams=Decimal(p), output_grams=Decimal(o))
        for p, o in [("100", "120"), ("150", "170"), ("250", "270")]
    ]
    stale_170 = variants[1].id

    resolution = resolve_portion_variant_by_yield(
        variants, "250/20", preferred_variant_id=stale_170
    )

    assert resolution is not None
    assert resolution.variant.output_grams == Decimal("270")
    assert resolution.is_scaled is False


def test_school_replacement_saves_explicit_output_and_requirement_uses_it(
    seeded_client,
) -> None:
    client, identities = seeded_client
    login(client, identities.admin.username, identities.admin_password)

    old_dish_id, _, old_dish_variants, _ = create_confirmed_card(
        client, card_number="OLD-1", name="Суп старий", variants=[("150", "150")]
    )
    old_drink_id, _, old_drink_variants, _ = create_confirmed_card(
        client, card_number="OLD-2", name="Чай старий", variants=[("100", "100")]
    )
    casserole_id, casserole_version, casserole_variants, casserole_ingredient = (
        create_confirmed_card(
            client,
            card_number="CAS-1",
            name="Запіканка рисова з ягідним кюлі",
            variants=[
                ("100", "120"),
                ("120", "140"),
                ("150", "170"),
                ("220", "240"),
                ("250", "270"),
            ],
        )
    )
    uzvar_id, uzvar_version, uzvar_variants, uzvar_ingredient = create_confirmed_card(
        client,
        card_number="UZV-1",
        name="Узвар із суміші сухофруктів",
        variants=[("100", "100"), ("150", "150"), ("180", "180"), ("200", "200")],
    )

    def template_item(position: int, card_id: str, name: str, yield_amount: str, variant: str):
        return {
            "position": position,
            "kind": "dish_card",
            "dish_card_id": card_id,
            "name": name,
            "allergen_codes": [],
            "portions": [
                {
                    "age_group": "11-14",
                    "yield_amount": yield_amount,
                    "dish_card_portion_variant_id": variant,
                    "nutrition": {},
                }
            ],
        }

    template = client.post(
        "/api/v1/menus/weekly",
        json={
            "title": "Меню з заміною",
            "meal_type": "lunch",
            "starts_on": SERVICE_DATE,
            "ends_on": "2026-07-10",
            "days": [
                {
                    "weekday": "monday",
                    "date": SERVICE_DATE,
                    "items": [
                        template_item(
                            1, old_dish_id, "Суп старий", "150", old_dish_variants["150"]
                        ),
                        template_item(
                            2, old_drink_id, "Чай старий", "100", old_drink_variants["100"]
                        ),
                    ],
                }
            ],
        },
        headers=csrf_headers(client),
    )
    assert template.status_code == 201
    published = client.post(
        f"/api/v1/menus/weekly/{template.json()['id']}/publish",
        json={"school_ids": [str(identities.own_school.id)]},
        headers=csrf_headers(client),
    )
    assert published.status_code == 200
    school_menu_id = published.json()["created_menu_ids"][0]

    login(client, identities.school_user.username, identities.school_user_password)
    school_menu = client.get(f"/api/v1/menus/weekly/{school_menu_id}").json()
    group = next(g for g in identities.own_school.groups if g.age_group.value == "11-14")
    servings = [{"school_group_id": str(group.id), "age_group": "11-14", "children_count": 10}]

    days = school_menu["days"]
    soup, drink = days[0]["items"]
    # What the fixed editor submits: new card, explicit operator output, no variant chosen.
    days[0]["items"] = [
        {
            **soup,
            "dish_card_id": casserole_id,
            "dish_card_version_id": casserole_version,
            "recipe_card_number": "CAS-1",
            "name": "Запіканка рисова з ягідним кюлі",
            "allergen_codes": [],
            "portions": [
                {
                    "age_group": "11-14",
                    "yield_amount": "250/20",
                    "dish_card_portion_variant_id": None,
                    "calculated_from": None,
                    "nutrition": {},
                }
            ],
            "servings": servings,
        },
        {
            **drink,
            "dish_card_id": uzvar_id,
            "dish_card_version_id": uzvar_version,
            "recipe_card_number": "UZV-1",
            "name": "Узвар із суміші сухофруктів",
            "allergen_codes": [],
            "portions": [
                {
                    "age_group": "11-14",
                    "yield_amount": "200",
                    "dish_card_portion_variant_id": None,
                    "calculated_from": None,
                    "nutrition": {},
                }
            ],
            "servings": servings,
        },
    ]

    saved = client.patch(
        f"/api/v1/menus/weekly/{school_menu_id}",
        json={"days": days, "revision": school_menu["revision"]},
        headers=csrf_headers(client),
    )
    assert saved.status_code == 200, saved.text
    casserole_item, uzvar_item = saved.json()["days"][0]["items"]

    assert casserole_item["id"] == soup["id"]
    assert casserole_item["is_school_customized"] is True
    assert casserole_item["portions"][0]["yield_amount"] == "250/20"
    assert (
        casserole_item["portions"][0]["dish_card_portion_variant_id"] == (casserole_variants["270"])
    )
    assert casserole_item["portions"][0]["calculated_from"] is None
    assert Decimal(casserole_item["portions"][0]["nutrition"]["kcal"]) == Decimal("270")

    assert uzvar_item["portions"][0]["yield_amount"] == "200"
    assert uzvar_item["portions"][0]["dish_card_portion_variant_id"] == uzvar_variants["200"]
    assert uzvar_item["portions"][0]["calculated_from"] is None

    generated = client.post(
        "/api/v1/menu-requirements/generate",
        json={"weekly_menu_id": school_menu_id, "weekday": "monday", "service_date": SERVICE_DATE},
        headers=csrf_headers(client),
    )
    assert generated.status_code == 200, generated.text
    requirement = next(
        item for item in generated.json()["items"] if item["school_group_id"] == str(group.id)
    )
    dishes = {dish["name"]: dish for dish in requirement["dishes"]}

    casserole_dish = dishes["Запіканка рисова з ягідним кюлі"]
    assert casserole_dish["yield_amount"] == "250/20"
    assert casserole_dish["portion_variant_id"] == casserole_variants["270"]
    uzvar_dish = dishes["Узвар із суміші сухофруктів"]
    assert uzvar_dish["yield_amount"] == "200"
    assert uzvar_dish["portion_variant_id"] == uzvar_variants["200"]

    rows = {row["ingredient_id"]: row for row in requirement["ingredient_rows"]}
    # net amount per person = output / 10 of the variant actually used
    assert Decimal(rows[casserole_ingredient]["cells"][0]["net_per_person_g"]) == Decimal("27")
    assert Decimal(rows[uzvar_ingredient]["cells"][0]["net_per_person_g"]) == Decimal("20")


# --- explicit output policy through the API -------------------------------------------------


def _template_item(position: int, card_id: str, name: str, yield_amount: str, variant: str | None):
    return {
        "position": position,
        "kind": "dish_card",
        "dish_card_id": card_id,
        "name": name,
        "allergen_codes": [],
        "portions": [
            {
                "age_group": "11-14",
                "yield_amount": yield_amount,
                "dish_card_portion_variant_id": variant,
                "nutrition": {},
            }
        ],
    }


def _publish(client: TestClient, identities, days: list[dict], school_ids: list[str]) -> dict:
    template = client.post(
        "/api/v1/menus/weekly",
        json={
            "title": "Меню політики виходу",
            "meal_type": "lunch",
            "starts_on": SERVICE_DATE,
            "ends_on": "2026-07-10",
            "days": days,
        },
        headers=csrf_headers(client),
    )
    assert template.status_code == 201, template.text
    published = client.post(
        f"/api/v1/menus/weekly/{template.json()['id']}/publish",
        json={"school_ids": school_ids},
        headers=csrf_headers(client),
    )
    assert published.status_code == 200, published.text
    copies = {}
    for menu_id in published.json()["created_menu_ids"]:
        menu = client.get(f"/api/v1/menus/weekly/{menu_id}").json()
        copies[menu["school_id"]] = menu_id
    return {"template": template.json(), "copies": copies}


def _group_11_14(identities):
    return next(g for g in identities.own_school.groups if g.age_group.value == "11-14")


def _servings(identities, count: int = 10) -> list[dict]:
    return [
        {
            "school_group_id": str(_group_11_14(identities).id),
            "age_group": "11-14",
            "children_count": count,
        }
    ]


def _patch(client: TestClient, menu: dict):
    return client.patch(
        f"/api/v1/menus/weekly/{menu['id']}",
        json={"days": menu["days"], "revision": menu["revision"]},
        headers=csrf_headers(client),
    )


def _generate(client: TestClient, menu_id: str, weekday: str, service_date: str, identities):
    response = client.post(
        "/api/v1/menu-requirements/generate",
        json={"weekly_menu_id": menu_id, "weekday": weekday, "service_date": service_date},
        headers=csrf_headers(client),
    )
    assert response.status_code == 200, response.text
    group_id = str(_group_11_14(identities).id)
    return next(item for item in response.json()["items"] if item["school_group_id"] == group_id)


def _casserole(client: TestClient):
    return create_confirmed_card(
        client,
        card_number="CAS-2",
        name="Запіканка рисова з ягідним кюлі",
        variants=CASSEROLE_VARIANTS,
    )


CASSEROLE_VARIANTS = [
    ("100", "120"),
    ("120", "140"),
    ("150", "170"),
    ("220", "240"),
    ("250", "270"),
]


def test_school_output_150_is_scaled_never_computed_as_170(seeded_client) -> None:
    client, identities = seeded_client
    login(client, identities.admin.username, identities.admin_password)
    soup_id, _, soup_variants, _ = create_confirmed_card(
        client, card_number="SOUP-2", name="Суп", variants=[("150", "150")]
    )
    casserole_id, casserole_version, variants, ingredient_id = _casserole(client)
    published = _publish(
        client,
        identities,
        [
            {
                "weekday": "monday",
                "date": SERVICE_DATE,
                "items": [_template_item(1, soup_id, "Суп", "150", soup_variants["150"])],
            }
        ],
        [str(identities.own_school.id)],
    )
    menu_id = published["copies"][str(identities.own_school.id)]

    login(client, identities.school_user.username, identities.school_user_password)
    menu = client.get(f"/api/v1/menus/weekly/{menu_id}").json()
    item = menu["days"][0]["items"][0]
    item.update(
        dish_card_id=casserole_id,
        dish_card_version_id=casserole_version,
        recipe_card_number="CAS-2",
        name="Запіканка рисова з ягідним кюлі",
        servings=_servings(identities),
    )
    # A stale variant from the previous dish must not matter either.
    item["portions"][0].update(
        yield_amount="150", dish_card_portion_variant_id=soup_variants["150"]
    )
    saved = _patch(client, menu)
    assert saved.status_code == 200, saved.text

    portion = saved.json()["days"][0]["items"][0]["portions"][0]
    assert portion["yield_amount"] == "150"
    assert portion["dish_card_portion_variant_id"] is None
    assert portion["calculated_from"] == {
        "portion_variant_id": variants["140"],
        "yield_amount": "140",
    }
    assert Decimal(portion["nutrition"]["kcal"]) == Decimal("150")

    requirement = _generate(client, menu_id, "monday", SERVICE_DATE, identities)
    dish = requirement["dishes"][0]
    assert dish["yield_amount"] == "150"
    assert dish["portion_variant_id"] == variants["140"]
    row = next(r for r in requirement["ingredient_rows"] if r["ingredient_id"] == ingredient_id)
    # 140 g variant uses 14 g; scaled to 150 g -> 15 g, never the 17 g of the 170 g variant.
    assert round(Decimal(row["cells"][0]["net_per_person_g"]), 6) == Decimal("15")


def test_saved_history_closed_days_and_requirements_are_not_rewritten(seeded_client) -> None:
    client, identities = seeded_client
    login(client, identities.admin.username, identities.admin_password)
    casserole_id, _, variants, ingredient_id = _casserole(client)
    days = [
        {
            "weekday": weekday,
            "date": date,
            "items": [
                _template_item(
                    1, casserole_id, "Запіканка рисова з ягідним кюлі", "270", variants["270"]
                )
            ],
        }
        for weekday, date in (("monday", SERVICE_DATE), ("tuesday", "2026-07-07"))
    ]
    published = _publish(client, identities, days, [str(identities.own_school.id)])
    menu_id = published["copies"][str(identities.own_school.id)]

    # Simulate a copy saved by the old editor: output 150 linked to the 150 -> 170 variant.
    collection = MongoClient(os.environ["MONGO_URI"])[os.environ["MONGO_DB"]]["weekly_menus"]
    document = collection.find_one({"_id": ObjectId(menu_id)})
    for day in document["days"]:
        portion = day["items"][0]["portions"][0]
        portion.update(
            yield_amount="150",
            dish_card_portion_variant_id=ObjectId(variants["170"]),
            calculated_from=None,
        )
    collection.replace_one({"_id": document["_id"]}, document)

    login(client, identities.school_user.username, identities.school_user_password)
    menu = client.get(f"/api/v1/menus/weekly/{menu_id}").json()
    for day in menu["days"]:
        day["items"][0]["servings"] = _servings(identities)
        # The client may send a different variant ID back; unchanged output wins over it.
        day["items"][0]["portions"][0]["dish_card_portion_variant_id"] = variants["240"]
    saved = _patch(client, menu)
    assert saved.status_code == 200, saved.text
    for day in saved.json()["days"]:
        portion = day["items"][0]["portions"][0]
        assert portion["yield_amount"] == "150"
        assert portion["dish_card_portion_variant_id"] == variants["170"]
        assert portion["calculated_from"] is None

    monday_requirement = _generate(client, menu_id, "monday", SERVICE_DATE, identities)
    assert monday_requirement["dishes"][0]["portion_variant_id"] == variants["170"]
    requirement_before = client.get(f"/api/v1/menu-requirements/{monday_requirement['id']}").json()

    closed = client.post(
        f"/api/v1/menus/weekly/{menu_id}/days/monday/close", headers=csrf_headers(client)
    )
    assert closed.status_code == 200, closed.text
    closed_menu = closed.json()
    closed_monday = next(day for day in closed_menu["days"] if day["weekday"] == "monday")

    tuesday = next(day for day in closed_menu["days"] if day["weekday"] == "tuesday")
    tuesday["items"][0]["portions"][0]["yield_amount"] = "250/20"
    saved = _patch(client, closed_menu)
    assert saved.status_code == 200, saved.text
    saved_days = {day["weekday"]: day for day in saved.json()["days"]}

    assert saved_days["monday"] == closed_monday
    assert (
        saved_days["tuesday"]["items"][0]["portions"][0]["dish_card_portion_variant_id"]
        == (variants["270"])
    )
    requirements = client.get(
        "/api/v1/menu-requirements",
        params={"weekly_menu_id": menu_id, "limit": 100},
    )
    assert requirements.status_code == 200, requirements.text
    monday_rows = [
        item for item in requirements.json()["items"] if item["service_date"] == SERVICE_DATE
    ]
    assert monday_rows, "closing the day keeps a Monday requirement"
    for row in monday_rows:
        current = client.get(f"/api/v1/menu-requirements/{row['id']}").json()
        assert current["dishes"] == requirement_before["dishes"]
        assert current["ingredient_rows"] == requirement_before["ingredient_rows"]
    assert ingredient_id in {r["ingredient_id"] for r in requirement_before["ingredient_rows"]}


def test_admin_edits_use_the_explicit_output(seeded_client) -> None:
    client, identities = seeded_client
    login(client, identities.admin.username, identities.admin_password)
    casserole_id, _, variants, _ = _casserole(client)
    published = _publish(
        client,
        identities,
        [
            {
                "weekday": "monday",
                "date": SERVICE_DATE,
                "items": [
                    _template_item(
                        1, casserole_id, "Запіканка рисова з ягідним кюлі", "270", variants["270"]
                    )
                ],
            }
        ],
        [str(identities.own_school.id)],
    )

    template = client.get(f"/api/v1/menus/weekly/{published['template']['id']}").json()
    template["days"][0]["items"][0]["portions"][0]["yield_amount"] = "150"
    saved_template = client.patch(
        f"/api/v1/menus/weekly/{template['id']}",
        json={"days": template["days"], "revision": template["revision"]},
        headers=csrf_headers(client),
    )
    assert saved_template.status_code == 200, saved_template.text
    template_portion = saved_template.json()["days"][0]["items"][0]["portions"][0]
    assert template_portion["dish_card_portion_variant_id"] is None
    assert template_portion["calculated_from"]["portion_variant_id"] == variants["140"]

    copy_id = published["copies"][str(identities.own_school.id)]
    copy = client.get(f"/api/v1/menus/weekly/{copy_id}").json()
    portion = copy["days"][0]["items"][0]["portions"][0]
    portion.update(yield_amount="250/20", dish_card_portion_variant_id=variants["170"])
    saved_copy = _patch(client, copy)
    assert saved_copy.status_code == 200, saved_copy.text
    assert (
        saved_copy.json()["days"][0]["items"][0]["portions"][0]["dish_card_portion_variant_id"]
        == variants["270"]
    )


def test_school_cannot_edit_another_schools_copy(seeded_client) -> None:
    client, identities = seeded_client
    login(client, identities.admin.username, identities.admin_password)
    casserole_id, _, variants, _ = _casserole(client)
    published = _publish(
        client,
        identities,
        [
            {
                "weekday": "monday",
                "date": SERVICE_DATE,
                "items": [
                    _template_item(
                        1, casserole_id, "Запіканка рисова з ягідним кюлі", "270", variants["270"]
                    )
                ],
            }
        ],
        [str(identities.other_school.id)],
    )
    other_copy = client.get(
        f"/api/v1/menus/weekly/{published['copies'][str(identities.other_school.id)]}"
    ).json()

    login(client, identities.school_user.username, identities.school_user_password)
    other_copy["days"][0]["items"][0]["portions"][0]["yield_amount"] = "250/20"
    response = _patch(client, other_copy)

    assert response.status_code in {403, 404}
