"""Release regression: LEGACY validation during publication / cycle assignment never rewrites
portions resolved with EXPLICIT_OUTPUT, across the whole lifecycle:

admin template -> publication -> cycle assignment -> school copy -> MenuRequirement.
"""

import os
from copy import deepcopy
from decimal import Decimal

from bson import ObjectId
from pymongo import MongoClient

from tests.test_school_dish_replacement_portion import (
    CASSEROLE_VARIANTS,
    _group_11_14,
    _template_item,
    create_confirmed_card,
    csrf_headers,
    login,
)

TEMPLATE_WEEK = ("2026-07-06", "2026-07-10")
ASSIGNED_MONDAY = "2026-07-13"
ASSIGNED_TUESDAY = "2026-07-14"
RESOLUTION_FIELDS = ("yield_amount", "dish_card_portion_variant_id", "calculated_from", "nutrition")


def _resolution(menu: dict) -> dict:
    """position-independent snapshot: (weekday, item name+position) -> portion resolution."""
    return {
        (day["weekday"], item["position"]): [
            {field: portion[field] for field in RESOLUTION_FIELDS} for portion in item["portions"]
        ]
        for day in menu["days"]
        for item in day["items"]
    }


def _calculation(requirement: dict) -> dict:
    return {
        "dishes": [
            {
                key: dish[key]
                for key in ("menu_item_id", "name", "portion_variant_id", "yield_amount")
            }
            for dish in requirement["dishes"]
        ],
        "rows": [
            {
                "ingredient_id": row["ingredient_id"],
                "cells": row["cells"],
                "per_person_total_g": row["per_person_total_g"],
                "issue_total_raw_g": row["issue_total_raw_g"],
            }
            for row in requirement["ingredient_rows"]
        ],
    }


def _patch(client, menu: dict, **extra):
    return client.patch(
        f"/api/v1/menus/weekly/{menu['id']}",
        json={"days": menu["days"], "revision": menu["revision"], **extra},
        headers=csrf_headers(client),
    )


def _requirements(client, menu_id: str, service_date: str) -> list[dict]:
    listing = client.get(
        "/api/v1/menu-requirements", params={"weekly_menu_id": menu_id, "limit": 100}
    )
    assert listing.status_code == 200, listing.text
    return [
        client.get(f"/api/v1/menu-requirements/{item['id']}").json()
        for item in listing.json()["items"]
        if item["service_date"] == service_date and item["weekly_menu_id"] == menu_id
    ]


def test_explicit_portions_survive_publication_assignment_and_requirements(
    seeded_client,
) -> None:
    client, identities = seeded_client
    login(client, identities.admin.username, identities.admin_password)
    casserole_id, _, casserole, casserole_ingredient = create_confirmed_card(
        client,
        card_number="CAS-L",
        name="Запіканка рисова з ягідним кюлі",
        variants=CASSEROLE_VARIANTS,
    )
    uzvar_id, _, uzvar, uzvar_ingredient = create_confirmed_card(
        client,
        card_number="UZV-L",
        name="Узвар із суміші сухофруктів",
        variants=[("100", "100"), ("150", "150"), ("180", "180"), ("200", "200")],
    )
    casserole_name = "Запіканка рисова з ягідним кюлі"

    # 1. Admin template, created through the editor API (EXPLICIT_OUTPUT on create).
    created = client.post(
        "/api/v1/menus/weekly",
        json={
            "title": "Цикл з явними виходами",
            "meal_type": "lunch",
            "starts_on": TEMPLATE_WEEK[0],
            "ends_on": TEMPLATE_WEEK[1],
            "days": [
                {
                    "weekday": "monday",
                    "date": TEMPLATE_WEEK[0],
                    "items": [
                        _template_item(1, casserole_id, casserole_name, "150", None),
                        _template_item(2, casserole_id, casserole_name, "250/20", None),
                        _template_item(3, uzvar_id, "Узвар із суміші сухофруктів", "200", None),
                        _template_item(4, casserole_id, casserole_name, "170", None),
                    ],
                },
                {
                    "weekday": "tuesday",
                    "date": "2026-07-07",
                    "items": [_template_item(1, casserole_id, casserole_name, "150", None)],
                },
            ],
        },
        headers=csrf_headers(client),
    )
    assert created.status_code == 201, created.text
    template_id = created.json()["id"]
    monday = created.json()["days"][0]["items"]
    assert monday[0]["portions"][0]["dish_card_portion_variant_id"] is None
    assert monday[0]["portions"][0]["calculated_from"] == {
        "portion_variant_id": casserole["140"],
        "yield_amount": "140",
    }
    assert monday[1]["portions"][0]["dish_card_portion_variant_id"] == casserole["270"]
    assert monday[2]["portions"][0]["dish_card_portion_variant_id"] == uzvar["200"]

    # Item 4 imitates a historical legacy portion: output 150 linked to the 150/170 variant.
    database = MongoClient(os.environ["MONGO_URI"])[os.environ["MONGO_DB"]]
    stored = database["weekly_menus"].find_one({"_id": ObjectId(template_id)})
    stored["days"][0]["items"][3]["portions"][0].update(
        yield_amount="150", dish_card_portion_variant_id=ObjectId(casserole["170"])
    )
    database["weekly_menus"].replace_one({"_id": stored["_id"]}, stored)
    template = client.get(f"/api/v1/menus/weekly/{template_id}").json()
    template_resolution = _resolution(template)

    # 2. Publication (LEGACY validation on a copy only).
    school_id = str(identities.own_school.id)
    published = client.post(
        f"/api/v1/menus/weekly/{template_id}/publish",
        json={"school_ids": [school_id]},
        headers=csrf_headers(client),
    )
    assert published.status_code == 200, published.text
    copy_a_id = published.json()["created_menu_ids"][0]
    assert _resolution(client.get(f"/api/v1/menus/weekly/{template_id}").json()) == (
        template_resolution
    )
    assert _resolution(client.get(f"/api/v1/menus/weekly/{copy_a_id}").json()) == (
        template_resolution
    )

    # 3. Cycle assignment to another week (template promotion + scheduled instance).
    assigned = client.post(
        f"/api/v1/menus/weekly/{template_id}/publish",
        json={"school_ids": [school_id], "starts_on": ASSIGNED_MONDAY},
        headers=csrf_headers(client),
    )
    assert assigned.status_code == 200, assigned.text
    instance_id = assigned.json()["source_menu_id"]
    copy_b_id = assigned.json()["created_menu_ids"][0]
    assert _resolution(client.get(f"/api/v1/menus/weekly/{instance_id}").json()) == (
        template_resolution
    )
    assert _resolution(client.get(f"/api/v1/menus/weekly/{copy_a_id}").json()) == (
        template_resolution
    )

    # 4. School copy of the assigned week.
    login(client, identities.school_user.username, identities.school_user_password)
    copy_b = client.get(f"/api/v1/menus/weekly/{copy_b_id}").json()
    assert _resolution(copy_b) == template_resolution
    group = _group_11_14(identities)
    for day in copy_b["days"]:
        for item in day["items"]:
            item["servings"] = [
                {"school_group_id": str(group.id), "age_group": "11-14", "children_count": 10}
            ]
    saved = _patch(client, copy_b)
    assert saved.status_code == 200, saved.text
    copy_b = saved.json()
    assert _resolution(copy_b) == template_resolution

    # 5. MenuRequirement for the assigned Monday.
    generated = client.post(
        "/api/v1/menu-requirements/generate",
        json={"weekly_menu_id": copy_b_id, "weekday": "monday", "service_date": ASSIGNED_MONDAY},
        headers=csrf_headers(client),
    )
    assert generated.status_code == 200, generated.text
    requirement = next(
        item for item in generated.json()["items"] if item["school_group_id"] == str(group.id)
    )
    items = copy_b["days"][0]["items"]
    dishes = {dish["menu_item_id"]: dish for dish in requirement["dishes"]}
    assert dishes[items[0]["id"]]["portion_variant_id"] == casserole["140"]
    assert dishes[items[0]["id"]]["yield_amount"] == "150"
    assert dishes[items[1]["id"]]["portion_variant_id"] == casserole["270"]
    assert dishes[items[1]["id"]]["yield_amount"] == "250/20"
    assert dishes[items[2]["id"]]["portion_variant_id"] == uzvar["200"]
    assert dishes[items[3]["id"]]["portion_variant_id"] == casserole["170"]  # stored history
    rows = {row["ingredient_id"]: row for row in requirement["ingredient_rows"]}
    casserole_cells = {
        cell["menu_item_id"]: Decimal(cell["net_per_person_g"])
        for cell in rows[casserole_ingredient]["cells"]
    }
    assert round(casserole_cells[items[0]["id"]], 6) == Decimal("15")  # 140 g variant x 150/140
    assert casserole_cells[items[1]["id"]] == Decimal("27")  # 270 g
    assert casserole_cells[items[3]["id"]] == Decimal("17")  # historical 170 g link kept as saved
    uzvar_cells = {
        cell["menu_item_id"]: Decimal(cell["net_per_person_g"])
        for cell in rows[uzvar_ingredient]["cells"]
    }
    assert uzvar_cells[items[2]["id"]] == Decimal("20")
    first_calculation = _calculation(requirement)

    # 6. Unrelated edit (Tuesday headcount) while the client echoes stale variant IDs.
    edited = deepcopy(copy_b)
    edited["days"][1]["items"][0]["servings"][0]["children_count"] = 7
    for item in edited["days"][0]["items"]:
        item["portions"][0]["dish_card_portion_variant_id"] = casserole["120"]
        item["portions"][0]["calculated_from"] = None
    saved = _patch(client, edited)
    assert saved.status_code == 200, saved.text
    copy_b = saved.json()
    assert _resolution(copy_b)[("monday", 1)] == template_resolution[("monday", 1)]
    assert {key: value for key, value in _resolution(copy_b).items() if key[0] == "monday"} == {
        key: value for key, value in template_resolution.items() if key[0] == "monday"
    }
    regenerated = client.post(
        "/api/v1/menu-requirements/generate",
        json={"weekly_menu_id": copy_b_id, "weekday": "monday", "service_date": ASSIGNED_MONDAY},
        headers=csrf_headers(client),
    )
    assert regenerated.status_code == 200, regenerated.text
    assert _calculation(regenerated.json()["items"][0]) == first_calculation

    # 7. Close Monday; later edits of Tuesday never touch it or its requirement.
    closed = client.post(
        f"/api/v1/menus/weekly/{copy_b_id}/days/monday/close", headers=csrf_headers(client)
    )
    assert closed.status_code == 200, closed.text
    copy_b = closed.json()
    closed_monday = deepcopy(copy_b["days"][0])
    closed_requirements = [
        _calculation(r) for r in _requirements(client, copy_b_id, ASSIGNED_MONDAY)
    ]
    assert closed_requirements == [first_calculation]

    copy_b["days"][1]["items"][0]["portions"][0]["yield_amount"] = "250/20"
    saved = _patch(client, copy_b)
    assert saved.status_code == 200, saved.text
    copy_b = saved.json()
    assert copy_b["days"][0] == closed_monday
    assert (
        copy_b["days"][1]["items"][0]["portions"][0]["dish_card_portion_variant_id"]
        == (casserole["270"])
    )
    assert [
        _calculation(r) for r in _requirements(client, copy_b_id, ASSIGNED_MONDAY)
    ] == closed_requirements

    # 8. Unrelated admin edit of the published template propagates without re-resolving.
    login(client, identities.admin.username, identities.admin_password)
    template = client.get(f"/api/v1/menus/weekly/{template_id}").json()
    for day in template["days"]:
        for item in day["items"]:
            item["portions"][0]["dish_card_portion_variant_id"] = casserole["120"]
    renamed = _patch(client, template, notes="Уточнено примітку")
    assert renamed.status_code == 200, renamed.text
    assert _resolution(renamed.json()) == template_resolution
    assert _resolution(client.get(f"/api/v1/menus/weekly/{copy_a_id}").json()) == (
        template_resolution
    )
    assert (
        _resolution(client.get(f"/api/v1/menus/weekly/{copy_b_id}").json())[("monday", 1)]
        == template_resolution[("monday", 1)]
    )
