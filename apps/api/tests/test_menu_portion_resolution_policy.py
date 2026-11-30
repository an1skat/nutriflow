"""Portion resolution policies: explicit output for menu editing, legacy for imports.

These tests use an in-memory catalog, so they need no database.
"""

from decimal import Decimal

import pytest
from beanie import PydanticObjectId

from app.modules.menus import reference_resolver
from app.modules.menus.models import (
    DailyMenuItem,
    MenuItemKind,
    MenuNutrition,
    MenuPortion,
    MenuPortionCalculationSource,
)
from app.modules.menus.reference_resolver import (
    MenuReferenceCatalog,
    PortionResolutionPolicy,
    resolve_menu_item_references,
)
from app.modules.nutrition.domain import NormativeContribution, NormativeGroupCode, NormativeUnit
from app.modules.recipe.models import (
    DishCard,
    DishCardVersion,
    DishCardVersionStatus,
    Nutrition,
    PortionVariant,
    resolve_portion_variant_by_yield,
    resolve_portion_variant_for_output,
)

pytestmark = pytest.mark.no_clean_database

CASSEROLE = [("100", "120"), ("120", "140"), ("150", "170"), ("220", "240"), ("250", "270")]


def make_variants(pairs: list[tuple[str, str]]) -> dict[str, PortionVariant]:
    return {
        output: PortionVariant(
            portion_grams=Decimal(portion),
            output_grams=Decimal(output),
            nutrition=Nutrition(
                kcal=Decimal(output), proteins=Decimal(1), fats=Decimal(1), carbs=Decimal(1)
            ),
        )
        for portion, output in pairs
    }


@pytest.fixture
def casserole(monkeypatch):
    variants = make_variants(CASSEROLE)
    # model_construct: no Beanie initialisation (and no database) is needed.
    card = DishCard.model_construct(
        id=PydanticObjectId(), card_number="CAS-1", name="Запіканка рисова"
    )
    version = DishCardVersion.model_construct(
        id=PydanticObjectId(),
        dish_card_id=card.id,
        version=1,
        status=DishCardVersionStatus.CONFIRMED,
        portion_variants=list(variants.values()),
        ingredient_amounts=[],
        allergen_ids=[],
    )
    card.current_version_id = version.id
    catalog = MenuReferenceCatalog(
        ingredients_by_id={},
        ingredients_by_name={},
        dish_cards_by_id={card.id: card},
        dish_cards_by_number={card.card_number: card},
        versions_by_id={version.id: version},
        allergens_by_id={},
    )

    async def load(_items):
        return catalog

    monkeypatch.setattr(reference_resolver.MenuReferenceCatalog, "load", load)
    return card, version, variants


def dish_item(card: DishCard, yield_amount: str, variant_id=None, *, item_id=None, **portion):
    return DailyMenuItem(
        id=item_id or PydanticObjectId(),
        position=1,
        kind=MenuItemKind.DISH_CARD,
        dish_card_id=card.id,
        dish_card_version_id=card.current_version_id,
        name=card.name,
        portions=[
            MenuPortion(
                age_group="11-14",
                yield_amount=yield_amount,
                dish_card_portion_variant_id=variant_id,
                **portion,
            )
        ],
    )


# --- pure policy -----------------------------------------------------------------------------


def test_explicit_output_policy_matches_outputs_only() -> None:
    variants = make_variants(CASSEROLE)
    values = list(variants.values())

    composite = resolve_portion_variant_for_output(values, "250/20")
    assert composite is not None and composite.variant is variants["270"]
    assert composite.is_scaled is False

    entered_150 = resolve_portion_variant_for_output(values, "150")
    assert entered_150 is not None
    assert entered_150.variant is variants["140"]
    assert entered_150.is_scaled is True
    assert entered_150.factor == Decimal("150") / Decimal("140")


def test_explicit_output_policy_ignores_stale_preferred_variant() -> None:
    variants = make_variants(CASSEROLE)
    values = list(variants.values())
    stale = variants["170"].id

    exact = resolve_portion_variant_for_output(values, "250/20", preferred_variant_id=stale)
    assert exact is not None and exact.variant is variants["270"]

    scaled = resolve_portion_variant_for_output(values, "260", preferred_variant_id=stale)
    assert scaled is not None and scaled.variant is variants["270"] and scaled.is_scaled


def test_legacy_import_policy_is_unchanged() -> None:
    variants = make_variants(CASSEROLE)
    legacy = resolve_portion_variant_by_yield(list(variants.values()), "150")

    # Workbook imports keep matching portion grams; only interactive editing changed.
    assert legacy is not None and legacy.variant is variants["170"] and not legacy.is_scaled


# --- resolver ---------------------------------------------------------------------------------


async def test_explicit_policy_resolves_entered_outputs(casserole) -> None:
    card, _, variants = casserole
    composite = dish_item(card, "250/20", variants["170"].id)
    plain_150 = dish_item(card, "150")

    await resolve_menu_item_references(
        [composite, plain_150], policy=PortionResolutionPolicy.EXPLICIT_OUTPUT
    )

    assert composite.portions[0].dish_card_portion_variant_id == variants["270"].id
    assert composite.portions[0].nutrition.kcal == Decimal("270")
    scaled = plain_150.portions[0]
    assert scaled.dish_card_portion_variant_id is None
    assert scaled.calculated_from == MenuPortionCalculationSource(
        portion_variant_id=variants["140"].id, yield_amount="140"
    )
    assert scaled.nutrition.kcal == Decimal("150.00")


async def test_legacy_policy_still_maps_portion_grams(casserole) -> None:
    card, _, variants = casserole
    item = dish_item(card, "150")

    await resolve_menu_item_references([item])

    assert item.portions[0].dish_card_portion_variant_id == variants["170"].id


async def test_unchanged_stored_portion_keeps_its_reference(casserole) -> None:
    card, _, variants = casserole
    item_id = PydanticObjectId()
    stored = dish_item(card, "150", variants["170"].id, item_id=item_id)
    # The client sends the same output back with a different (or no) variant ID.
    submitted = dish_item(card, "150", variants["240"].id, item_id=item_id)

    await resolve_menu_item_references(
        [submitted],
        policy=PortionResolutionPolicy.EXPLICIT_OUTPUT,
        previous_items={item_id: stored},
    )

    assert submitted.portions[0].dish_card_portion_variant_id == variants["170"].id
    assert submitted.portions[0].calculated_from is None
    assert submitted.portions[0].nutrition.kcal == Decimal("170")


async def test_unchanged_scaled_portion_keeps_its_calculation_source(casserole) -> None:
    card, _, variants = casserole
    item_id = PydanticObjectId()
    source = MenuPortionCalculationSource(portion_variant_id=variants["120"].id, yield_amount="120")
    stored = dish_item(card, "150", item_id=item_id, calculated_from=source)

    submitted = dish_item(card, "150", item_id=item_id)
    await resolve_menu_item_references(
        [submitted],
        policy=PortionResolutionPolicy.EXPLICIT_OUTPUT,
        previous_items={item_id: stored},
    )

    assert submitted.portions[0].calculated_from == source
    assert submitted.portions[0].nutrition.kcal == Decimal("150.00")


async def test_changed_output_or_card_is_resolved_explicitly(casserole) -> None:
    card, _, variants = casserole
    item_id = PydanticObjectId()
    stored = dish_item(card, "170", variants["170"].id, item_id=item_id)

    submitted = dish_item(card, "250/20", variants["170"].id, item_id=item_id)
    await resolve_menu_item_references(
        [submitted],
        policy=PortionResolutionPolicy.EXPLICIT_OUTPUT,
        previous_items={item_id: stored},
    )

    assert submitted.portions[0].dish_card_portion_variant_id == variants["270"].id
    assert submitted.portions[0].yield_amount == "250/20"

    renamed = dish_item(card, "170", variants["170"].id, item_id=item_id)
    renamed.name = "Інша страва"
    other_dish = dish_item(card, "170", variants["170"].id, item_id=item_id)
    other_dish.dish_card_version_id = PydanticObjectId()
    assert (
        reference_resolver._unchanged_stored_dish_portion(stored, renamed, renamed.portions[0])
        is None
    )
    assert (
        reference_resolver._unchanged_stored_dish_portion(
            stored, other_dish, other_dish.portions[0]
        )
        is None
    )


async def test_product_contributions_follow_the_saved_output(casserole) -> None:
    item_id = PydanticObjectId()
    stale = [
        NormativeContribution(
            group_code=NormativeGroupCode.BREAD, amount=30, unit=NormativeUnit.GRAM
        )
    ]

    def product(name: str, yield_amount: str) -> DailyMenuItem:
        return DailyMenuItem(
            id=item_id,
            position=1,
            kind=MenuItemKind.PRODUCT,
            name=name,
            portions=[
                MenuPortion(
                    age_group="11-14",
                    yield_amount=yield_amount,
                    nutrition=MenuNutrition(),
                    normative_contributions=stale,
                )
            ],
        )

    stored = product("Хліб цільнозерновий з тв.сиром", "30/15")
    stored.portions[0].normative_contributions = []
    await resolve_menu_item_references([stored])
    assert [c.amount for c in stored.portions[0].normative_contributions] == [30, 15]

    unchanged = product("Хліб цільнозерновий з тв.сиром", "30/15")
    unchanged.portions[0].normative_contributions = stored.portions[0].normative_contributions
    resized = product("Хліб цільнозерновий з тв.сиром", "40/20")
    swapped = product("Яблуко", "30/15")
    for submitted in (unchanged, resized, swapped):
        await resolve_menu_item_references(
            [submitted],
            policy=PortionResolutionPolicy.EXPLICIT_OUTPUT,
            previous_items={item_id: stored},
        )

    assert [c.amount for c in unchanged.portions[0].normative_contributions] == [30, 15]
    assert [c.amount for c in resized.portions[0].normative_contributions] == [40, 20]
    assert swapped.portions[0].normative_contributions == []
