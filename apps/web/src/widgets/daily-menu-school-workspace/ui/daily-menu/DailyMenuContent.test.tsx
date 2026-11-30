import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type {
  DishCard,
  DishCardVersion,
  Ingredient,
  PortionVariant,
} from '@/entities/recipe/model/Recipe';
import type { SchoolGroup } from '@/entities/school-group/model/SchoolGroup';
import type {
  DailyMenu,
  DailyMenuItem,
  MenuPortion,
} from '@/entities/weekly-menu/model/WeeklyMenu';

import {
  DayMenuPanel,
  applyPortionVariant,
  applyPortionYield,
  buildDailyMenuUpdatePayload,
  buildDishCardReplacement,
  buildProductMenuItem,
  canEditDailyMenuItemYield,
  createNewDailyMenuItem,
  isSchoolAddedDailyMenuItem,
  resequenceDayItemPositions,
} from './DailyMenuContent';

const versionsById = vi.hoisted(() => new Map<string, unknown>());

vi.mock('@/entities/recipe/api/RecipeQueries', () => ({
  dishCardVersionQueryOptions: (id: string) => ({
    queryKey: ['version', id],
    queryFn: async () => versionsById.get(id) ?? null,
  }),
  useDishCards: () => ({
    data: {
      items: [
        {
          id: 'dish-2',
          card_number: '2.17',
          name: 'Рис з овочами',
          current_version_id: 'version-2',
        },
      ],
    },
    isPending: false,
    isError: false,
  }),
  useIngredients: () => ({
    data: { items: [{ id: 'bread', name: 'Хліб пшеничний', unit: 'g' }] },
    isPending: false,
    isError: false,
  }),
}));

const group: SchoolGroup = {
  id: 'group-1',
  school_id: 'school-1',
  name: '1-А',
  age_group: '6-11',
  is_active: true,
  created_at: '2026-07-01T00:00:00Z',
  updated_at: '2026-07-01T00:00:00Z',
};

const ingredient: Ingredient = {
  id: 'bread',
  name: 'Хліб пшеничний',
  normalized_name: 'хліб пшеничний',
  unit: 'g',
  normative_group_id: null,
  normative_contributions: [],
  aliases: [],
  is_active: true,
  created_at: '2026-07-01T00:00:00Z',
  updated_at: '2026-07-01T00:00:00Z',
};

const dishCard: DishCard = {
  id: 'dish-2',
  card_number: '2.17',
  name: 'Рис з овочами',
  category: null,
  source: null,
  is_active: true,
  current_version_id: 'version-2',
  created_at: '2026-07-01T00:00:00Z',
  updated_at: '2026-07-01T00:00:00Z',
};

const dishVersion: DishCardVersion = {
  id: 'version-2',
  dish_card_id: 'dish-2',
  version: 1,
  status: 'confirmed',
  source_import_id: null,
  source_file_name: null,
  source_page: null,
  recognized_warnings: [],
  recognition_errors: [],
  allergen_ids: [],
  technology_text: null,
  portion_variants: [
    {
      id: 'portion-2',
      age_group: '6-11',
      portion_grams: '150',
      output_grams: '150',
      nutrition: { kcal: '100', proteins: '5', fats: '3', carbs: '15' },
      normative_contributions: [],
    },
  ],
  ingredient_amounts: [],
  created_at: '2026-07-01T00:00:00Z',
  updated_at: '2026-07-01T00:00:00Z',
  created_by: null,
};

function menuItem(id = 'item-1'): DailyMenuItem {
  return {
    id,
    position: id.startsWith('new:') ? 2 : 1,
    kind: 'dish_card',
    source_text: null,
    recipe_card_number: '1.01',
    dish_card_id: 'dish-1',
    dish_card_version_id: 'version-1',
    product_ingredient_id: null,
    product_name_snapshot: null,
    name: id.startsWith('new:') ? 'Хліб пшеничний' : 'Овочевий суп',
    allergen_codes: [],
    portions: [
      {
        age_group: '6-11',
        yield_amount: '200',
        dish_card_portion_variant_id: null,
        calculated_from: null,
        nutrition: { kcal: null, proteins: null, fats: null, carbs: null },
      },
    ],
    servings: [{ school_group_id: group.id, age_group: group.age_group, children_count: 12 }],
    notes: null,
    is_school_added: id.startsWith('new:'),
    is_school_customized: false,
  };
}

function day(items: DailyMenuItem[] = [menuItem()], closed = false): DailyMenu {
  return {
    weekday: 'monday',
    date: '2026-07-06',
    items,
    notes: null,
    closed_at: closed ? '2026-07-06T15:00:00Z' : null,
    closed_by: closed ? 'user-1' : null,
    close_reason: closed ? 'manual' : null,
  };
}

function renderPanel(overrides: Partial<Parameters<typeof DayMenuPanel>[0]> = {}) {
  const props = {
    day: day(),
    displayDate: '2026-07-06',
    groups: [group],
    readOnly: false,
    onDishChange: vi.fn(async () => undefined),
    onAddItem: vi.fn(async () => undefined),
    onRemoveItem: vi.fn(),
    onPortionYieldChange: vi.fn(),
    onPortionVariantSelect: vi.fn(),
    onChildrenCountChange: vi.fn(),
    ...overrides,
  };
  render(
    <QueryClientProvider client={new QueryClient()}>
      <DayMenuPanel {...props} />
    </QueryClientProvider>
  );
  return props;
}

describe('school daily menu item additions', () => {
  beforeEach(() => vi.clearAllMocks());

  it('offers both catalog types from + Додати позицію', () => {
    const productProps = renderPanel();
    fireEvent.click(screen.getByRole('button', { name: '+ Додати позицію' }));
    fireEvent.click(screen.getByRole('button', { name: 'Оберіть техкарту або продукт' }));
    fireEvent.click(screen.getByRole('button', { name: 'Пром. вироб.' }));
    fireEvent.click(screen.getByRole('option', { name: /Хліб пшеничний/ }));
    expect(productProps.onAddItem).toHaveBeenCalledWith({
      kind: 'product',
      ingredient: expect.objectContaining({ id: 'bread', name: 'Хліб пшеничний' }),
    });

    const dishProps = renderPanel();
    fireEvent.click(screen.getAllByRole('button', { name: '+ Додати позицію' })[1]);
    fireEvent.click(screen.getByRole('button', { name: 'Оберіть техкарту або продукт' }));
    fireEvent.click(screen.getByRole('option', { name: /Рис з овочами/ }));
    expect(dishProps.onAddItem).toHaveBeenCalledWith({
      kind: 'dish_card',
      dishCard: expect.objectContaining({ id: 'dish-2', name: 'Рис з овочами' }),
    });
  });

  it('allows removing template and unsaved items but edits yield only for the unsaved item', () => {
    const unsavedItem = menuItem('new:test-item');
    const props = renderPanel({ day: day([menuItem(), unsavedItem]) });

    expect(screen.getAllByRole('button', { name: /Видалити позицію/ })).toHaveLength(2);
    fireEvent.click(screen.getByRole('button', { name: 'Видалити позицію Овочевий суп' }));
    fireEvent.click(screen.getByRole('button', { name: 'Видалити позицію Хліб пшеничний' }));
    expect(props.onRemoveItem).toHaveBeenCalledWith('item-1');
    expect(props.onRemoveItem).toHaveBeenCalledWith('new:test-item');

    fireEvent.change(screen.getByLabelText('Вихід для 6-11 років'), {
      target: { value: '30' },
    });
    expect(props.onPortionYieldChange).toHaveBeenCalledWith('new:test-item', 0, '30');
  });

  it('does not expose add or remove controls for a closed day', () => {
    renderPanel({ day: day([menuItem(), menuItem('new:test-item')], true), readOnly: true });

    expect(screen.queryByRole('button', { name: '+ Додати позицію' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Видалити позицію/ })).not.toBeInTheDocument();
  });

  it('keeps ordinary replacement working for an existing item', () => {
    const props = renderPanel();

    fireEvent.click(screen.getByRole('button', { name: 'Овочевий суп' }));
    fireEvent.click(screen.getByRole('option', { name: /Рис з овочами/ }));

    expect(props.onDishChange).toHaveBeenCalledWith('item-1', {
      kind: 'dish_card',
      dishCard: expect.objectContaining({ id: 'dish-2', name: 'Рис з овочами' }),
    });
  });

  it('builds both item kinds and omits only the unsaved id from PATCH payloads', () => {
    const sourceDay = day();
    const blank = createNewDailyMenuItem(sourceDay, [group]);
    const product = buildProductMenuItem(blank, ingredient);
    const dish = buildDishCardReplacement(blank, dishCard, dishVersion);

    expect(product).toMatchObject({
      position: 2,
      kind: 'product',
      product_ingredient_id: 'bread',
      servings: [{ school_group_id: 'group-1', children_count: 12 }],
    });
    expect(dish).toMatchObject({
      position: 2,
      kind: 'dish_card',
      dish_card_id: 'dish-2',
      dish_card_version_id: 'version-2',
    });

    const unchangedPayload = buildDailyMenuUpdatePayload([sourceDay]);
    expect(unchangedPayload.days?.[0].items[0].id).toBe('item-1');

    const addedPayload = buildDailyMenuUpdatePayload([day([menuItem(), product])]);
    expect(addedPayload.days?.[0].items[1]).not.toHaveProperty('id');
    expect(addedPayload.days?.[0].items[1].is_school_added).toBe(true);
  });

  it('handles empty day without crashing and sets position to 1', () => {
    const emptyDay = day([]);
    const newItem = createNewDailyMenuItem(emptyDay, [group]);

    expect(newItem.position).toBe(1);
    expect(newItem.name).toBe('Нова позиція');
    expect(newItem.is_school_added).toBe(true);
    expect(newItem.portions.length).toBeGreaterThanOrEqual(1);
    expect(newItem.portions[0].yield_amount).toBe('');
  });

  it('initializes blank portions with empty yield rather than copying from existing soup item', () => {
    const soupItem = menuItem('soup-1');
    soupItem.portions = [
      {
        age_group: '6-11',
        yield_amount: '250',
        dish_card_portion_variant_id: null,
        calculated_from: null,
        nutrition: { kcal: '120', proteins: '4', fats: '3', carbs: '18' },
      },
      {
        age_group: '11-14',
        yield_amount: '300',
        dish_card_portion_variant_id: null,
        calculated_from: null,
        nutrition: { kcal: '150', proteins: '5', fats: '4', carbs: '22' },
      },
    ];
    const sourceDay = day([soupItem]);
    const newItem = createNewDailyMenuItem(sourceDay, [group]);

    for (const portion of newItem.portions) {
      expect(portion.yield_amount).toBe('');
      expect(portion.nutrition.kcal).toBeNull();
    }
  });

  it('resequences day items sequentially without gaps', () => {
    const item1 = { ...menuItem('i1'), position: 1 };
    const item2 = { ...menuItem('i2'), position: 2 };
    const item4 = { ...menuItem('i4'), position: 5 };
    const testDay = day([item1, item2, item4]);

    const resequenced = resequenceDayItemPositions(testDay);
    expect(resequenced.items.map((i) => i.position)).toEqual([1, 2, 3]);
  });

  it('allows yield editing and removal on already-saved school-added items', () => {
    const savedSchoolItem: DailyMenuItem = {
      ...menuItem('db-item-6'),
      is_school_added: true,
      name: 'Хліб пшеничний',
    };
    expect(isSchoolAddedDailyMenuItem(savedSchoolItem)).toBe(true);

    const props = renderPanel({ day: day([menuItem('db-item-1'), savedSchoolItem]) });
    expect(
      screen.getByRole('button', { name: 'Видалити позицію Хліб пшеничний' })
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Видалити позицію Хліб пшеничний' }));
    expect(props.onRemoveItem).toHaveBeenCalledWith('db-item-6');

    fireEvent.change(screen.getByLabelText('Вихід для 6-11 років'), {
      target: { value: '45' },
    });
    expect(props.onPortionYieldChange).toHaveBeenCalledWith('db-item-6', 0, '45');
  });
});

it('includes the not served flag and zero servings when saving a day', () => {
  const marked = day();
  marked.not_served = true;
  marked.items[0].servings[0].children_count = 0;
  const payload = buildDailyMenuUpdatePayload([marked]);
  expect(payload.days?.[0].not_served).toBe(true);
  expect(payload.days?.[0].items[0].servings?.[0].children_count).toBe(0);
  marked.not_served = false;
  expect(buildDailyMenuUpdatePayload([marked]).days?.[0].not_served).toBe(false);
});

describe('dish card replacement never inherits the previous dish portion', () => {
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
      nutrition: { kcal: `${outputGrams}0`, proteins: '1', fats: '1', carbs: '1' },
      normative_contributions: [],
    };
  }

  function cardVersion(cardId: string, versionId: string, variants: PortionVariant[]) {
    const card: DishCard = { ...dishCard, id: cardId, current_version_id: versionId };
    const version: DishCardVersion = {
      ...dishVersion,
      id: versionId,
      dish_card_id: cardId,
      portion_variants: variants,
    };
    return { card, version };
  }

  function oldDish(yieldAmount: string, overrides: Partial<DailyMenuItem> = {}): DailyMenuItem {
    return {
      ...menuItem('old-dish'),
      dish_card_id: 'old-card',
      dish_card_version_id: 'old-version',
      portions: [
        {
          age_group: '11-14',
          yield_amount: yieldAmount,
          dish_card_portion_variant_id: 'old-variant',
          calculated_from: { portion_variant_id: 'old-variant', yield_amount: '180' },
          nutrition: { kcal: '999', proteins: '9', fats: '9', carbs: '9' },
        },
      ],
      ...overrides,
    };
  }

  const unresolved = {
    yield_amount: '',
    dish_card_portion_variant_id: null,
    calculated_from: null,
    nutrition: { kcal: null, proteins: null, fats: null, carbs: null },
  };

  const casseroleVariants = [
    variant('c-120', '100', '120'),
    variant('c-140', '120', '140'),
    variant('c-170', '150', '170'),
    variant('c-240', '220', '240'),
    variant('c-270', '250', '270'),
  ];

  it('casserole regression: old yield 150 does not select the 150 -> 170 variant', () => {
    const { card, version } = cardVersion('casserole', 'casserole-v1', casseroleVariants);

    const replaced = buildDishCardReplacement(oldDish('150'), card, version);

    expect(replaced.dish_card_id).toBe('casserole');
    expect(replaced.portions[0]).toMatchObject({ age_group: '11-14', ...unresolved });
    expect(replaced.portions[0].dish_card_portion_variant_id).not.toBe('c-170');
  });

  it('uzvar regression: old yield 100 does not keep or select the 100 variant', () => {
    const { card, version } = cardVersion('uzvar', 'uzvar-v1', [
      variant('u-100', '100', '100'),
      variant('u-150', '150', '150'),
      variant('u-180', '180', '180'),
      variant('u-200', '200', '200'),
    ]);

    const replaced = buildDishCardReplacement(oldDish('100'), card, version);

    expect(replaced.portions[0]).toMatchObject(unresolved);
  });

  it('auto-selects the single variant mapped to the portion age group', () => {
    const { card, version } = cardVersion('card-age', 'card-age-v1', [
      variant('a-6', '150', '150', '6-11'),
      variant('a-11', '200', '200', '11-14'),
      variant('a-14', '250', '250', '14-18'),
    ]);

    const replaced = buildDishCardReplacement(oldDish('150'), card, version);

    expect(replaced.portions[0]).toMatchObject({
      yield_amount: '200',
      dish_card_portion_variant_id: 'a-11',
      calculated_from: null,
      nutrition: { kcal: '2000', proteins: '1', fats: '1', carbs: '1' },
    });
  });

  it('does not auto-select when several variants share the portion age group', () => {
    const { card, version } = cardVersion('card-dup', 'card-dup-v1', [
      variant('d-1', '150', '150', '11-14'),
      variant('d-2', '200', '200', '11-14'),
    ]);

    expect(buildDishCardReplacement(oldDish('150'), card, version).portions[0]).toMatchObject(
      unresolved
    );
  });

  it('auto-selects the only variant of the technical card', () => {
    const { card, version } = cardVersion('single', 'single-v1', [variant('s-1', '180', '200')]);

    const replaced = buildDishCardReplacement(oldDish('180'), card, version);

    expect(replaced.portions[0]).toMatchObject({
      yield_amount: '200',
      dish_card_portion_variant_id: 's-1',
      calculated_from: null,
    });
  });

  it('never falls back to the first variant when the mapping is ambiguous', () => {
    const { card, version } = cardVersion('generic', 'generic-v1', [
      variant('g-first', '100', '100'),
      variant('g-second', '200', '200'),
    ]);

    for (const previousYield of ['', '999', '100']) {
      const replaced = buildDishCardReplacement(oldDish(previousYield), card, version);
      expect(replaced.portions[0].dish_card_portion_variant_id).toBeNull();
      expect(replaced.portions[0].yield_amount).toBe('');
    }
  });

  it('marks a replaced template dish as customized so its output can be entered', () => {
    const { card, version } = cardVersion('casserole', 'casserole-v1', casseroleVariants);
    const replaced = buildDishCardReplacement(oldDish('150'), card, version);

    expect(replaced.is_school_customized).toBe(true);
    expect(canEditDailyMenuItemYield(oldDish('150'))).toBe(false);
    expect(canEditDailyMenuItemYield(replaced)).toBe(true);
  });

  it('reselecting the same card and version is a no-op', () => {
    const current = oldDish('250/20', {
      dish_card_id: 'casserole',
      dish_card_version_id: 'casserole-v1',
    });
    const { card, version } = cardVersion('casserole', 'casserole-v1', casseroleVariants);

    expect(buildDishCardReplacement(current, card, version)).toBe(current);
  });

  it('a newer version of the same card keeps the yield and matches only by output', () => {
    const { card, version } = cardVersion('casserole', 'casserole-v2', casseroleVariants);

    const byOutput = buildDishCardReplacement(
      oldDish('250/20', { dish_card_id: 'casserole', dish_card_version_id: 'casserole-v1' }),
      card,
      version
    );
    expect(byOutput.portions[0]).toMatchObject({
      yield_amount: '250/20',
      dish_card_portion_variant_id: 'c-270',
      calculated_from: null,
    });

    const byPortionOnly = buildDishCardReplacement(
      oldDish('150', { dish_card_id: 'casserole', dish_card_version_id: 'casserole-v1' }),
      card,
      version
    );
    expect(byPortionOnly.portions[0]).toMatchObject({
      yield_amount: '150',
      dish_card_portion_variant_id: null,
      calculated_from: null,
    });
  });

  it('requires the operator to enter the output of an unresolved replaced dish', () => {
    const { card, version } = cardVersion('casserole', 'casserole-v1', casseroleVariants);
    const replaced = buildDishCardReplacement(oldDish('150'), card, version);
    const props = renderPanel({ day: day([replaced]) });

    const input = screen.getByLabelText('Вихід для 11-14 років');
    expect(input).toHaveValue('');
    expect(input).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByRole('alert')).toHaveTextContent('Вкажіть вихід порції');

    fireEvent.change(input, { target: { value: '250/20' } });
    expect(props.onPortionYieldChange).toHaveBeenCalledWith('old-dish', 0, '250/20');
  });
});

describe('school editor shows technical-card outputs', () => {
  const casseroleVariants: PortionVariant[] = [
    ['c-120', '100', '120'],
    ['c-170', '150', '170'],
    ['c-270', '250', '270'],
  ].map(([id, portion, output]) => ({
    id,
    age_group: null,
    portion_grams: portion,
    output_grams: output,
    nutrition: { kcal: output, proteins: '1', fats: '1', carbs: '1' },
    normative_contributions: [],
  }));

  function replacedCasserole(yieldAmount = ''): DailyMenuItem {
    versionsById.set('casserole-v1', {
      ...dishVersion,
      id: 'casserole-v1',
      dish_card_id: 'casserole',
      portion_variants: casseroleVariants,
    });
    return {
      ...menuItem('old-dish'),
      dish_card_id: 'casserole',
      dish_card_version_id: 'casserole-v1',
      name: 'Запіканка рисова',
      is_school_customized: true,
      portions: [
        {
          age_group: '6-11',
          yield_amount: yieldAmount,
          dish_card_portion_variant_id: null,
          calculated_from: null,
          nutrition: { kcal: null, proteins: null, fats: null, carbs: null },
        },
      ],
    };
  }

  it('lists the card outputs in Ukrainian and selects one explicitly', async () => {
    const props = renderPanel({ day: day([replacedCasserole()]) });

    const select = await screen.findByLabelText('Варіант техкарти для 6-11 років');
    expect(screen.getByRole('option', { name: 'Оберіть вихід з техкарти' })).toBeDisabled();
    expect(screen.getByRole('option', { name: 'вихід 270 г · порція 250 г' })).toBeInTheDocument();

    fireEvent.change(select, { target: { value: 'c-270' } });
    expect(props.onPortionVariantSelect).toHaveBeenCalledWith(
      'old-dish',
      0,
      expect.objectContaining({ id: 'c-270' }),
      ''
    );
  });

  it('typing a composite output links the variant whose output it sums to', async () => {
    const props = renderPanel({ day: day([replacedCasserole()]) });
    await screen.findByLabelText('Варіант техкарти для 6-11 років');

    fireEvent.change(screen.getByLabelText('Вихід для 6-11 років'), {
      target: { value: '250/20' },
    });
    expect(props.onPortionVariantSelect).toHaveBeenCalledWith(
      'old-dish',
      0,
      expect.objectContaining({ id: 'c-270' }),
      '250/20'
    );

    fireEvent.change(screen.getByLabelText('Вихід для 6-11 років'), { target: { value: '150' } });
    expect(props.onPortionYieldChange).toHaveBeenCalledWith('old-dish', 0, '150');
    expect(props.onPortionVariantSelect).not.toHaveBeenCalledWith(
      'old-dish',
      0,
      expect.objectContaining({ id: 'c-170' }),
      '150'
    );
  });

  it('applies a chosen variant, keeping a composite output that sums to it', () => {
    const portion = replacedCasserole('250/20').portions[0];

    expect(applyPortionVariant(portion, casseroleVariants[2], '250/20')).toMatchObject({
      yield_amount: '250/20',
      dish_card_portion_variant_id: 'c-270',
      calculated_from: null,
      nutrition: { kcal: '270' },
    });
    expect(applyPortionVariant(portion, casseroleVariants[0], '250/20')).toMatchObject({
      yield_amount: '120',
      dish_card_portion_variant_id: 'c-120',
    });
  });

  it('a typed output drops a stale dish reference and stale product contributions', () => {
    const dish = replacedCasserole('270');
    const stale = { ...dish.portions[0], dish_card_portion_variant_id: 'c-270' };

    expect(applyPortionYield(dish, stale, '260')).toMatchObject({
      yield_amount: '260',
      dish_card_portion_variant_id: null,
      calculated_from: null,
      nutrition: { kcal: null },
    });

    const product = buildProductMenuItem(menuItem('new:bread'), ingredient);
    const productPortion = {
      ...product.portions[0],
      yield_amount: '30',
      normative_contributions: [
        {
          group_code: 'bread',
          amount: '30',
          unit: 'g',
          basis: 'per_portion',
          portion_equivalent: '1',
        },
      ],
    } as MenuPortion;
    expect(applyPortionYield(product, productPortion, '40')).toMatchObject({
      yield_amount: '40',
      normative_contributions: [],
    });
  });
});

describe('school product replacement', () => {
  it('does not carry the previous dish output into a product', () => {
    const replaced = buildProductMenuItem(menuItem(), ingredient);

    expect(replaced).toMatchObject({
      kind: 'product',
      product_ingredient_id: 'bread',
      is_school_customized: true,
    });
    expect(replaced.portions[0]).toMatchObject({
      yield_amount: '',
      dish_card_portion_variant_id: null,
      calculated_from: null,
      normative_contributions: [],
    });
    expect(canEditDailyMenuItemYield(replaced)).toBe(true);
  });

  it('reselecting the same product is a no-op', () => {
    const bread: DailyMenuItem = {
      ...menuItem(),
      kind: 'product',
      dish_card_id: null,
      dish_card_version_id: null,
      product_ingredient_id: 'bread',
    };

    expect(buildProductMenuItem(bread, ingredient)).toBe(bread);
  });
});
