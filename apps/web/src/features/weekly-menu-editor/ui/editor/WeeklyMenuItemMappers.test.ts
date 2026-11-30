import { act, renderHook } from '@testing-library/react';
import { useForm } from 'react-hook-form';
import { describe, expect, it } from 'vitest';

import type {
  DishCard,
  DishCardVersion,
  Ingredient,
  PortionVariant,
} from '@/entities/recipe/model/Recipe';

import type { WeeklyMenuFormValues } from '../../model/WeeklyMenuFormSchema';
import {
  applyDishCardProductSelection,
  applyDishCardSelection,
  applyIngredientSelection,
  applyPortionVariantSelection,
  syncNutritionFromVersion,
} from './WeeklyMenuItemMappers';

type FormItem = WeeklyMenuFormValues['days'][number]['items'][number];

function variant(
  id: string,
  portionGrams: string,
  outputGrams: string,
  ageGroup: PortionVariant['age_group'] = null
): PortionVariant {
  return {
    id,
    age_group: ageGroup,
    portion_grams: portionGrams,
    output_grams: outputGrams,
    nutrition: { kcal: outputGrams, proteins: '1', fats: '1', carbs: '1' },
    normative_contributions: [],
  };
}

const casseroleVariants = [
  variant('c-120', '100', '120'),
  variant('c-140', '120', '140'),
  variant('c-170', '150', '170'),
  variant('c-240', '220', '240'),
  variant('c-270', '250', '270'),
];

function version(id: string, cardId: string, variants: PortionVariant[]): DishCardVersion {
  return {
    id,
    dish_card_id: cardId,
    version: 1,
    status: 'confirmed',
    source_import_id: null,
    source_file_name: null,
    source_page: null,
    recognized_warnings: [],
    recognition_errors: [],
    allergen_ids: [],
    technology_text: null,
    portion_variants: variants,
    ingredient_amounts: [],
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
    created_by: null,
  };
}

function card(id: string, versionId: string): DishCard {
  return {
    id,
    card_number: id.toUpperCase(),
    name: `Страва ${id}`,
    category: null,
    source: null,
    is_active: true,
    current_version_id: versionId,
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
  };
}

function item(overrides: Partial<FormItem> = {}): FormItem {
  return {
    id: 'item-1',
    kind: 'dish_card',
    source_text: '',
    recipe_card_number: 'OLD',
    dish_card_id: 'old-card',
    dish_card_version_id: 'old-version',
    product_ingredient_id: null,
    product_name_snapshot: '',
    name: 'Суп старий',
    allergen_codes: [],
    portions: [
      {
        age_group: '11-14',
        yield_amount: '150',
        dish_card_portion_variant_id: 'old-variant',
        calculated_from: null,
        normative_contributions: [],
        nutrition: { kcal: '999', proteins: '9', fats: '9', carbs: '9' },
      },
    ],
    servings: [],
    notes: '',
    ...overrides,
  };
}

function setup(initialItem: FormItem = item()) {
  const { result } = renderHook(() =>
    useForm<WeeklyMenuFormValues>({
      defaultValues: {
        title: 'Меню',
        meal_type: 'lunch',
        cycle_week: '',
        starts_on: '2026-07-06',
        notes: '',
        days: [{ weekday: 'monday', date: '', notes: '', items: [initialItem] }],
      } as unknown as WeeklyMenuFormValues,
    })
  );
  const form = result.current;
  const current = () => form.getValues('days.0.items.0');
  const portion = () => current().portions[0];
  const sync = (dishVersion: DishCardVersion, trusted: boolean[] = []) =>
    act(() => syncNutritionFromVersion(form, 0, 0, current(), dishVersion, trusted));
  return { form, current, portion, sync };
}

describe('admin editor dish replacement', () => {
  const casseroleVersion = version('casserole-v1', 'casserole', casseroleVariants);

  it('clears the previous dish output and does not auto-pick an ambiguous variant', () => {
    const { form, current, portion, sync } = setup();

    act(() => applyDishCardSelection(form, 0, 0, card('casserole', 'casserole-v1')));
    sync(casseroleVersion);

    expect(current()).toMatchObject({ dish_card_id: 'casserole', name: 'Страва casserole' });
    expect(portion()).toMatchObject({
      yield_amount: '',
      dish_card_portion_variant_id: null,
      calculated_from: null,
      nutrition: { kcal: '', proteins: '', fats: '', carbs: '' },
    });
  });

  it('auto-picks a unique age-group variant or a single variant after replacement', () => {
    const ageVersion = version('age-v1', 'age', [
      variant('a-6', '150', '150', '6-11'),
      variant('a-11', '200', '200', '11-14'),
    ]);
    const { form, portion, sync } = setup();

    act(() => applyDishCardSelection(form, 0, 0, card('age', 'age-v1')));
    sync(ageVersion);
    expect(portion()).toMatchObject({ yield_amount: '200', dish_card_portion_variant_id: 'a-11' });

    const single = setup();
    act(() => applyDishCardSelection(single.form, 0, 0, card('single', 'single-v1')));
    single.sync(version('single-v1', 'single', [variant('s-1', '180', '200')]));
    expect(single.portion()).toMatchObject({
      yield_amount: '200',
      dish_card_portion_variant_id: 's-1',
    });
  });

  it('reselecting the same card and version keeps the stored portion', () => {
    const stored = item({ dish_card_id: 'casserole', dish_card_version_id: 'casserole-v1' });
    const { form, portion } = setup(stored);

    act(() => applyDishCardSelection(form, 0, 0, card('casserole', 'casserole-v1')));

    expect(portion()).toEqual(stored.portions[0]);
    expect(form.formState.isDirty).toBe(false);
  });

  it('a newer version of the same card keeps the output and resolves it by output only', () => {
    const stored = item({
      dish_card_id: 'casserole',
      dish_card_version_id: 'casserole-v1',
      portions: [
        { ...item().portions[0], yield_amount: '250/20', dish_card_portion_variant_id: 'c-170' },
      ],
    });
    const { form, portion, sync } = setup(stored);

    act(() => applyDishCardSelection(form, 0, 0, card('casserole', 'casserole-v2')));
    sync(version('casserole-v2', 'casserole', casseroleVariants), [false]);

    expect(portion()).toMatchObject({
      yield_amount: '250/20',
      dish_card_portion_variant_id: 'c-270',
      calculated_from: null,
      nutrition: { kcal: '270' },
    });
  });

  it('keeps a stored (even legacy) reference while its output is unchanged', () => {
    const legacy = item({
      dish_card_id: 'casserole',
      dish_card_version_id: 'casserole-v1',
      portions: [
        { ...item().portions[0], yield_amount: '150', dish_card_portion_variant_id: 'c-170' },
      ],
    });
    const { portion, sync } = setup(legacy);

    sync(casseroleVersion, [true]);

    expect(portion()).toEqual(legacy.portions[0]);
  });

  it('an edited output beats a stale variant ID and scales proportionally when needed', () => {
    const stale = item({
      dish_card_id: 'casserole',
      dish_card_version_id: 'casserole-v1',
      portions: [
        { ...item().portions[0], yield_amount: '250/20', dish_card_portion_variant_id: 'c-170' },
      ],
    });
    const { form, portion, sync } = setup(stale);

    sync(casseroleVersion, [false]);
    expect(portion()).toMatchObject({
      dish_card_portion_variant_id: 'c-270',
      calculated_from: null,
    });

    act(() => form.setValue('days.0.items.0.portions.0.yield_amount', '150'));
    sync(casseroleVersion, [false]);
    expect(portion()).toMatchObject({
      yield_amount: '150',
      dish_card_portion_variant_id: null,
      calculated_from: { portion_variant_id: 'c-140', yield_amount: '140' },
      nutrition: { kcal: '150' },
    });
  });

  it('selecting a variant keeps a composite output that sums to it', () => {
    const { form, portion } = setup(
      item({
        dish_card_id: 'casserole',
        dish_card_version_id: 'casserole-v1',
        portions: [{ ...item().portions[0], yield_amount: '250/20' }],
      })
    );

    act(() => applyPortionVariantSelection(form, 0, 0, 0, casseroleVariants[4]));
    expect(portion()).toMatchObject({
      yield_amount: '250/20',
      dish_card_portion_variant_id: 'c-270',
    });

    act(() => applyPortionVariantSelection(form, 0, 0, 0, casseroleVariants[3]));
    expect(portion()).toMatchObject({ yield_amount: '240', dish_card_portion_variant_id: 'c-240' });
  });
});

describe('admin editor product replacement', () => {
  const apple: Ingredient = {
    id: 'apple',
    name: 'Яблуко',
    normalized_name: 'яблуко',
    unit: 'g',
    normative_group_id: null,
    normative_contributions: [],
    aliases: [],
    is_active: true,
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
  };

  it('does not carry the previous dish output into a product', () => {
    const { form, current, portion } = setup();

    act(() => applyIngredientSelection(form, 0, 0, apple));

    expect(current()).toMatchObject({ kind: 'product', product_ingredient_id: 'apple' });
    expect(portion()).toMatchObject({
      yield_amount: '',
      dish_card_portion_variant_id: null,
      normative_contributions: [],
      nutrition: { kcal: '' },
    });
  });

  it('reselecting the same product keeps its output', () => {
    const stored = item({ kind: 'product', product_ingredient_id: 'apple', dish_card_id: null });
    const { form, portion } = setup(stored);

    act(() => applyIngredientSelection(form, 0, 0, apple));

    expect(portion()).toEqual(stored.portions[0]);
  });

  it('switching product inside a multi-product card does not keep the old output', () => {
    const fruitVersion = {
      ...version('fruit-v1', 'fruit', [
        variant('pear-100', '100', '100'),
        variant('pear-150', '150', '150'),
        variant('apple-120', '120', '120'),
      ]),
      ingredient_amounts: [
        ['Груша', 'pear-100'],
        ['Груша', 'pear-150'],
        ['Яблуко', 'apple-120'],
      ].map(([name, variantId]) => ({
        ingredient_id: null,
        ingredient_name_snapshot: name,
        gross_amount: '1',
        net_amount: '1',
        unit: 'g',
        amount_basis: 'per_portion' as const,
        portion_variant_id: variantId,
        notes: null,
      })),
    } as DishCardVersion;
    const fruit = item({ recipe_card_number: '12.01', name: 'Банан' });

    const pear = setup(fruit);
    act(() => applyDishCardProductSelection(pear.form, 0, 0, 'Груша', fruitVersion));
    expect(pear.portion()).toMatchObject({ yield_amount: '', dish_card_portion_variant_id: null });

    const appleItem = setup(fruit);
    act(() => applyDishCardProductSelection(appleItem.form, 0, 0, 'Яблуко', fruitVersion));
    expect(appleItem.portion()).toMatchObject({
      yield_amount: '120',
      dish_card_portion_variant_id: 'apple-120',
    });
  });
});
