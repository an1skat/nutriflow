import type { UseFormReturn } from 'react-hook-form';

import {
  type PortionVariantResolution,
  resolvePortionVariantForOutput,
  resolveReplacementPortionVariant,
  scaleNutritionValue,
} from '@/entities/recipe/model/PortionResolution';
import type {
  Allergen,
  DishCard,
  DishCardVersion,
  Ingredient,
  PortionVariant,
} from '@/entities/recipe/model/Recipe';
import { normalizeGramAmount } from '@/shared/lib/Portion';

import type { WeeklyMenuFormValues } from '../../model/WeeklyMenuFormSchema';

type MenuForm = UseFormReturn<WeeklyMenuFormValues>;
type FormItem = WeeklyMenuFormValues['days'][number]['items'][number];

const PRODUCT_CARD_NUMBER = '12.01';

/**
 * Selecting a technical card. Reselecting the same card and version is a no-op. A newer
 * version of the same card keeps the outputs (resolved again by output only). A DIFFERENT card
 * never inherits the previous dish's outputs: they are cleared and `syncNutritionFromVersion`
 * fills only unambiguous variants once the version is loaded.
 */
export function applyDishCardSelection(
  form: MenuForm,
  dayIndex: number,
  itemIndex: number,
  dishCard: DishCard
) {
  const current = form.getValues(`days.${dayIndex}.items.${itemIndex}` as const);
  const isSameDishCard = current.kind === 'dish_card' && current.dish_card_id === dishCard.id;

  if (isSameDishCard && current.dish_card_version_id === dishCard.current_version_id) {
    return;
  }

  current.portions.forEach((portion, portionIndex) => {
    resetPortion(
      form,
      dayIndex,
      itemIndex,
      portionIndex,
      isSameDishCard ? portion.yield_amount : ''
    );
  });
  setItemField(form, dayIndex, itemIndex, 'kind', 'dish_card');
  setItemField(form, dayIndex, itemIndex, 'dish_card_id', dishCard.id);
  setItemField(form, dayIndex, itemIndex, 'dish_card_version_id', dishCard.current_version_id);
  setItemField(form, dayIndex, itemIndex, 'recipe_card_number', dishCard.card_number);
  setItemField(form, dayIndex, itemIndex, 'source_text', dishCard.source ?? '');
  setItemField(form, dayIndex, itemIndex, 'name', dishCard.name);
  setItemField(form, dayIndex, itemIndex, 'product_ingredient_id', null);
  setItemField(form, dayIndex, itemIndex, 'product_name_snapshot', '');
  setItemField(form, dayIndex, itemIndex, 'allergen_codes', []);
}

/** Choosing another product of a multi-product card (12.01) is a dish replacement too. */
export function applyDishCardProductSelection(
  form: MenuForm,
  dayIndex: number,
  itemIndex: number,
  productName: string,
  version: DishCardVersion
) {
  const item = form.getValues(`days.${dayIndex}.items.${itemIndex}` as const);
  if (item.name === productName) {
    return;
  }

  const variants = productVariantsByName(version, productName);
  setItemField(form, dayIndex, itemIndex, 'name', productName);
  item.portions.forEach((portion, portionIndex) => {
    const variant = resolveReplacementPortionVariant(portion.age_group, variants);
    resetPortion(form, dayIndex, itemIndex, portionIndex, variant ? variant.output_grams : '');
    if (variant) {
      applyResolution(form, dayIndex, itemIndex, portionIndex, {
        variant,
        factor: 1,
        isScaled: false,
      });
    }
  });
}

/** Industrial products have no variants: a different product never inherits the old output. */
export function applyIngredientSelection(
  form: MenuForm,
  dayIndex: number,
  itemIndex: number,
  ingredient: Ingredient
) {
  const current = form.getValues(`days.${dayIndex}.items.${itemIndex}` as const);
  if (current.kind === 'product' && current.product_ingredient_id === ingredient.id) {
    return;
  }

  current.portions.forEach((_portion, portionIndex) => {
    resetPortion(form, dayIndex, itemIndex, portionIndex, '');
  });
  setItemField(form, dayIndex, itemIndex, 'kind', 'product');
  setItemField(form, dayIndex, itemIndex, 'product_ingredient_id', ingredient.id);
  setItemField(form, dayIndex, itemIndex, 'product_name_snapshot', ingredient.name);
  setItemField(form, dayIndex, itemIndex, 'name', ingredient.name);
  setItemField(form, dayIndex, itemIndex, 'source_text', 'пром. вироб.');
  setItemField(form, dayIndex, itemIndex, 'dish_card_id', null);
  setItemField(form, dayIndex, itemIndex, 'dish_card_version_id', null);
  setItemField(form, dayIndex, itemIndex, 'recipe_card_number', '');
  setItemField(form, dayIndex, itemIndex, 'allergen_codes', []);
}

/** The operator picked one of the card's outputs from the variant list. */
export function applyPortionVariantSelection(
  form: MenuForm,
  dayIndex: number,
  itemIndex: number,
  portionIndex: number,
  variant: PortionVariant
) {
  const path = `days.${dayIndex}.items.${itemIndex}.portions.${portionIndex}` as const;
  const currentYield = form.getValues(`${path}.yield_amount`);
  const keepsWrittenYield =
    normalizeGramAmount(currentYield) !== null &&
    normalizeGramAmount(currentYield) === normalizeGramAmount(variant.output_grams);

  form.setValue(`${path}.yield_amount`, keepsWrittenYield ? currentYield : variant.output_grams, {
    shouldDirty: true,
  });
  form.setValue(`${path}.normative_contributions`, [], { shouldDirty: true });
  applyResolution(form, dayIndex, itemIndex, portionIndex, { variant, factor: 1, isScaled: false });
}

/** Variants that can back this menu item (multi-product cards are narrowed to the product). */
export function menuItemPortionVariants(
  item: Pick<FormItem, 'recipe_card_number' | 'name'>,
  version: DishCardVersion
): PortionVariant[] {
  return item.recipe_card_number === PRODUCT_CARD_NUMBER
    ? productVariantsByName(version, item.name)
    : version.portion_variants;
}

/**
 * Keeps the item's portions consistent with the loaded version.
 *
 * - empty output: only an unambiguous variant is filled in (never the first variant);
 * - `trustedPortions[i]`: the output is unchanged since the stored menu was loaded, so its
 *   stored reference is left exactly as saved (historical data is not rewritten);
 * - otherwise the entered output is resolved by output only, scaling when needed.
 */
export function syncNutritionFromVersion(
  form: MenuForm,
  dayIndex: number,
  itemIndex: number,
  item: FormItem,
  version: DishCardVersion,
  trustedPortions: boolean[] = []
) {
  const variants = menuItemPortionVariants(item, version);
  if (!variants.length) {
    return;
  }
  const variantIds = new Set(variants.map((variant) => variant.id));

  item.portions.forEach((portion, portionIndex) => {
    if (!portion.yield_amount.trim()) {
      const variant = resolveReplacementPortionVariant(portion.age_group, variants);
      if (variant) {
        form.setValue(
          `days.${dayIndex}.items.${itemIndex}.portions.${portionIndex}.yield_amount`,
          variant.output_grams,
          { shouldDirty: true }
        );
        applyResolution(form, dayIndex, itemIndex, portionIndex, {
          variant,
          factor: 1,
          isScaled: false,
        });
      }
      return;
    }

    const storedVariantId =
      portion.dish_card_portion_variant_id ?? portion.calculated_from?.portion_variant_id ?? null;
    if (trustedPortions[portionIndex] && storedVariantId && variantIds.has(storedVariantId)) {
      return;
    }

    applyResolution(
      form,
      dayIndex,
      itemIndex,
      portionIndex,
      resolvePortionVariantForOutput(
        variants,
        portion.yield_amount,
        portion.age_group,
        portion.dish_card_portion_variant_id
      )
    );
  });
}

function productVariantsByName(version: DishCardVersion, productName: string) {
  const variantIds = new Set(
    version.ingredient_amounts
      .filter((amount) => amount.ingredient_name_snapshot === productName)
      .map((amount) => amount.portion_variant_id)
  );
  return version.portion_variants.filter((variant) => variantIds.has(variant.id));
}

export function syncAllergensFromVersion(
  form: MenuForm,
  dayIndex: number,
  itemIndex: number,
  currentCodes: string[],
  version: DishCardVersion,
  allergenOptions: Allergen[]
) {
  if (currentCodes.length || !version.allergen_ids.length || !allergenOptions.length) {
    return;
  }

  const allergenById = new Map(allergenOptions.map((allergen) => [allergen.id, allergen.code]));
  const resolvedCodes = version.allergen_ids
    .map((allergenId) => allergenById.get(allergenId))
    .filter((value): value is string => Boolean(value));

  if (!resolvedCodes.length) {
    return;
  }

  form.setValue(`days.${dayIndex}.items.${itemIndex}.allergen_codes`, [...new Set(resolvedCodes)], {
    shouldDirty: false,
  });
}

function applyResolution(
  form: MenuForm,
  dayIndex: number,
  itemIndex: number,
  portionIndex: number,
  resolution: PortionVariantResolution | null
) {
  const path = `days.${dayIndex}.items.${itemIndex}.portions.${portionIndex}` as const;
  const variant = resolution?.variant;
  const factor = resolution?.factor ?? 1;

  form.setValue(
    `${path}.dish_card_portion_variant_id`,
    resolution && !resolution.isScaled ? (variant?.id ?? null) : null
  );
  form.setValue(
    `${path}.calculated_from`,
    resolution?.isScaled && variant
      ? { portion_variant_id: variant.id, yield_amount: variant.output_grams }
      : null
  );
  form.setValue(`${path}.nutrition.kcal`, scaleNutritionValue(variant?.nutrition.kcal, factor));
  form.setValue(
    `${path}.nutrition.proteins`,
    scaleNutritionValue(variant?.nutrition.proteins, factor)
  );
  form.setValue(`${path}.nutrition.fats`, scaleNutritionValue(variant?.nutrition.fats, factor));
  form.setValue(`${path}.nutrition.carbs`, scaleNutritionValue(variant?.nutrition.carbs, factor));
}

function resetPortion(
  form: MenuForm,
  dayIndex: number,
  itemIndex: number,
  portionIndex: number,
  yieldAmount: string
) {
  const path = `days.${dayIndex}.items.${itemIndex}.portions.${portionIndex}` as const;
  form.setValue(`${path}.yield_amount`, yieldAmount, { shouldDirty: true });
  form.setValue(`${path}.dish_card_portion_variant_id`, null, { shouldDirty: true });
  form.setValue(`${path}.calculated_from`, null, { shouldDirty: true });
  form.setValue(`${path}.normative_contributions`, [], { shouldDirty: true });
  form.setValue(`${path}.nutrition.kcal`, '', { shouldDirty: true });
  form.setValue(`${path}.nutrition.proteins`, '', { shouldDirty: true });
  form.setValue(`${path}.nutrition.fats`, '', { shouldDirty: true });
  form.setValue(`${path}.nutrition.carbs`, '', { shouldDirty: true });
}

function setItemField<
  Field extends
    | 'kind'
    | 'dish_card_id'
    | 'dish_card_version_id'
    | 'recipe_card_number'
    | 'source_text'
    | 'name'
    | 'product_ingredient_id'
    | 'product_name_snapshot'
    | 'allergen_codes',
>(form: MenuForm, dayIndex: number, itemIndex: number, field: Field, value: FormItem[Field]) {
  // react-hook-form's path typing cannot follow the generic field name.
  form.setValue(`days.${dayIndex}.items.${itemIndex}.${field}` as never, value as never, {
    shouldDirty: true,
  });
}
