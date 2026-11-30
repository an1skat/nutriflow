'use client';

import type { ReactNode } from 'react';
import { useEffect, useRef, useState } from 'react';

import { useQuery } from '@tanstack/react-query';
import { Check, ChevronDown, Filter, Package, Trash2, Utensils } from 'lucide-react';

import {
  dishCardVersionQueryOptions,
  useDishCards,
  useIngredients,
} from '@/entities/recipe/api/RecipeQueries';
import {
  resolvePortionVariantForOutput,
  resolveReplacementPortionVariant,
} from '@/entities/recipe/model/PortionResolution';
import type {
  DishCard,
  DishCardVersion,
  Ingredient,
  PortionVariant,
} from '@/entities/recipe/model/Recipe';
import { PortionVariantSelect } from '@/entities/recipe/ui/PortionVariantSelect';
import type { SchoolGroup } from '@/entities/school-group/model/SchoolGroup';
import type {
  DailyMenu,
  DailyMenuItem,
  MenuPortion,
  WeeklyMenu,
  WeeklyMenuUpdatePayload,
} from '@/entities/weekly-menu/model/WeeklyMenu';
import {
  AGE_GROUP_LABELS,
  WEEKDAY_LABELS,
  WEEKDAY_ORDER,
} from '@/entities/weekly-menu/model/WeeklyMenu';
import { resolveEffectiveDayDate } from '@/features/weekly-menu-editor/model/WeeklyMenuFormSchema';
import { normalizeGramAmount } from '@/shared/lib/Portion';
import { LoadingSpinner } from '@/shared/ui/LoadingSpinner';

export type CatalogFilter = 'dish_cards' | 'products' | 'all';

export type CatalogSelection =
  | {
      kind: 'dish_card';
      dishCard: DishCard;
    }
  | {
      kind: 'product';
      ingredient: Ingredient;
    };

const UNSAVED_ITEM_ID_PREFIX = 'new:';

export function DayMenuPanel({
  day,
  displayDate,
  groups,
  readOnly,
  onDishChange,
  onAddItem,
  onRemoveItem,
  onPortionYieldChange,
  onPortionVariantSelect,
  onChildrenCountChange,
}: {
  day: DailyMenu;
  displayDate: string;
  groups: SchoolGroup[];
  readOnly: boolean;
  onDishChange: (itemId: string, item: CatalogSelection) => Promise<void>;
  onAddItem: (item: CatalogSelection) => Promise<void>;
  onRemoveItem: (itemId: string) => void;
  onPortionYieldChange: (itemId: string, portionIndex: number, value: string) => void;
  onPortionVariantSelect?: (
    itemId: string,
    portionIndex: number,
    variant: PortionVariant,
    yieldAmount: string
  ) => void;
  onChildrenCountChange: (group: SchoolGroup, childrenCount: number) => void;
}) {
  const [isAddPickerOpen, setIsAddPickerOpen] = useState(false);

  return (
    <section className={`nf-panel ${readOnly ? 'border-slate-300 bg-slate-100' : ''}`}>
      <div className="nf-panel-header">
        <div>
          <p className="nf-eyebrow">Обраний день</p>
          <h2 className="nf-panel-title">
            {WEEKDAY_LABELS[day.weekday]} · {formatFullMenuDate(displayDate)}
          </h2>
        </div>
        <div className="flex flex-wrap items-center justify-end gap-3">
          <span className="text-xs font-bold text-slate-600">
            {readOnly ? 'Лише перегляд' : `${day.items.length} страв`}
          </span>
          {!readOnly ? (
            <button
              type="button"
              className="nf-button nf-button-secondary"
              onClick={() => setIsAddPickerOpen((current) => !current)}
            >
              + Додати позицію
            </button>
          ) : null}
        </div>
      </div>
      {isAddPickerOpen && !readOnly ? (
        <div className="border-b border-slate-200 bg-emerald-50/50 p-4">
          <p className="mb-2 text-sm font-bold text-slate-800">Оберіть нову позицію</p>
          <DishPicker
            selectedItem={null}
            disabled={false}
            onSelect={(item) => {
              void onAddItem(item);
              setIsAddPickerOpen(false);
            }}
          />
        </div>
      ) : null}
      {day.notes ? (
        <div className="border-b border-slate-200 bg-slate-50 px-4 py-3 text-sm text-slate-700">
          {day.notes}
        </div>
      ) : null}
      <section className="border-b border-slate-200 bg-slate-50 p-4">
        <div className="mb-3">
          <p className="text-sm font-bold text-slate-800">Кількість дітей за групами</p>
          <p className="mt-0.5 text-xs text-slate-500">
            Вказуйте фактичну кількість дітей без пробних порцій.
          </p>
        </div>
        <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
          {groups.map((group) => (
            <div
              key={group.id}
              className="flex items-center justify-between gap-3 border border-slate-200 bg-white p-3"
            >
              <div className="min-w-0">
                <p className="truncate text-sm font-bold text-slate-800">{group.name}</p>
                <p className="text-[11px] text-slate-500">{AGE_GROUP_LABELS[group.age_group]}</p>
              </div>
              <ChildrenCountInput
                aria-label={`${group.name}: кількість дітей`}
                count={getGroupChildrenCount(day, group.id)}
                disabled={readOnly}
                onChange={(count) => onChildrenCountChange(group, count)}
              />
            </div>
          ))}
        </div>
      </section>
      <div className="divide-y divide-slate-200">
        {[...day.items]
          .sort((left, right) => left.position - right.position)
          .map((item) => (
            <DishRow
              key={item.id}
              item={item}
              readOnly={readOnly}
              onDishChange={(selectedItem) => void onDishChange(item.id, selectedItem)}
              onRemove={() => onRemoveItem(item.id)}
              onPortionYieldChange={
                canEditDailyMenuItemYield(item)
                  ? (portionIndex, value) => onPortionYieldChange(item.id, portionIndex, value)
                  : undefined
              }
              onPortionVariantSelect={
                canEditDailyMenuItemYield(item) && onPortionVariantSelect
                  ? (portionIndex, variant, yieldAmount) =>
                      onPortionVariantSelect(item.id, portionIndex, variant, yieldAmount)
                  : undefined
              }
            />
          ))}
      </div>
      <div
        className={`border-t px-4 py-3 text-xs ${
          readOnly
            ? 'border-slate-300 bg-slate-100 text-slate-600'
            : 'border-amber-300 bg-amber-50 text-amber-950'
        }`}
      >
        {readOnly ? (
          'Дані доступні лише для перегляду.'
        ) : (
          <>
            <strong>Важливо:</strong> перед закриттям дня зміни буде збережено автоматично.
          </>
        )}
      </div>
    </section>
  );
}

function DishRow({
  item,
  readOnly,
  onDishChange,
  onRemove,
  onPortionYieldChange,
  onPortionVariantSelect,
}: {
  item: DailyMenuItem;
  readOnly: boolean;
  onDishChange: (item: CatalogSelection) => void;
  onRemove?: () => void;
  onPortionYieldChange?: (portionIndex: number, value: string) => void;
  onPortionVariantSelect?: (
    portionIndex: number,
    variant: PortionVariant,
    yieldAmount: string
  ) => void;
}) {
  const isSchoolAdded = isSchoolAddedDailyMenuItem(item);
  const onYieldChange = readOnly ? undefined : onPortionYieldChange;

  return (
    <article className={`p-4 ${readOnly ? 'bg-slate-100 text-slate-500' : 'bg-white'}`}>
      <div className="min-w-0">
        <div className="mb-2 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-xs font-bold text-slate-500">
            <span className="flex size-6 items-center justify-center border border-slate-300 bg-slate-50 tabular-nums">
              {item.position}
            </span>
            <span>{isSchoolAdded ? 'Нова позиція' : 'Страва'}</span>
          </div>
          {onRemove && !readOnly ? (
            <button
              type="button"
              className="nf-button nf-button-ghost min-h-9 px-2 text-red-700"
              aria-label={`Видалити позицію ${item.name}`}
              onClick={onRemove}
            >
              <Trash2 className="size-4" aria-hidden />
              Видалити
            </button>
          ) : null}
        </div>
        <DishPicker selectedItem={item} disabled={readOnly} onSelect={onDishChange} />
        <div className="mt-3 grid gap-3 sm:grid-cols-[minmax(140px,0.55fr)_1fr]">
          <div className="border border-slate-200 bg-slate-50 p-3">
            <p className="text-[11px] font-bold uppercase tracking-wide text-slate-500">Техкарта</p>
            <p className="mt-1 text-sm font-bold text-slate-900">{getTechnicalCardLabel(item)}</p>
          </div>
          {onYieldChange && item.kind === 'dish_card' && item.dish_card_version_id ? (
            <EditableDishCardNutrition
              versionId={item.dish_card_version_id}
              portions={item.portions}
              onYieldChange={onYieldChange}
              onVariantSelect={onPortionVariantSelect}
            />
          ) : (
            <NutritionSummary portions={item.portions} onYieldChange={onYieldChange} />
          )}
        </div>
      </div>
    </article>
  );
}

function ChildrenCountInput({
  count,
  disabled,
  onChange,
  'aria-label': ariaLabel,
}: {
  count: number | null;
  disabled: boolean;
  onChange: (count: number) => void;
  'aria-label': string;
}) {
  return (
    <div className="flex shrink-0 items-center border border-slate-300 bg-white">
      <button
        type="button"
        className="flex size-9 items-center justify-center text-lg font-bold text-slate-700 hover:bg-slate-100 disabled:text-slate-300"
        aria-label={`${ariaLabel}: зменшити`}
        disabled={disabled || !count}
        onClick={() => onChange(Math.max(0, (count ?? 0) - 1))}
      >
        −
      </button>
      <input
        type="text"
        inputMode="numeric"
        pattern="[0-9]*"
        className="h-9 w-16 border-x border-slate-300 text-center text-sm font-bold tabular-nums outline-none disabled:bg-slate-100"
        aria-label={ariaLabel}
        value={count ?? ''}
        placeholder={count === null ? '—' : undefined}
        disabled={disabled}
        onFocus={(event) => event.currentTarget.select()}
        onChange={(event) => onChange(normalizeChildrenCount(event.target.value))}
      />
      <button
        type="button"
        className="flex size-9 items-center justify-center text-lg font-bold text-slate-700 hover:bg-slate-100 disabled:text-slate-300"
        aria-label={`${ariaLabel}: збільшити`}
        disabled={disabled || count === 100000}
        onClick={() => onChange(Math.min(100000, (count ?? 0) + 1))}
      >
        +
      </button>
    </div>
  );
}

function getGroupChildrenCount(day: DailyMenu, schoolGroupId: string): number | null {
  const counts = day.items.map(
    (item) =>
      item.servings.find((serving) => serving.school_group_id === schoolGroupId)?.children_count ??
      0
  );

  return counts.every((count) => count === counts[0]) ? (counts[0] ?? 0) : null;
}

function DishPicker({
  selectedItem,
  disabled,
  onSelect,
}: {
  selectedItem: DailyMenuItem | null;
  disabled: boolean;
  onSelect: (item: CatalogSelection) => void;
}) {
  const [isOpen, setIsOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState<CatalogFilter>('dish_cards');
  const pickerRef = useRef<HTMLDivElement>(null);
  const shouldLoadDishCards = isOpen && filter !== 'products';
  const shouldLoadIngredients = isOpen && filter !== 'dish_cards';
  const dishCards = useDishCards(query, shouldLoadDishCards);
  const ingredients = useIngredients(query, shouldLoadIngredients);
  const visibleDishCards = shouldLoadDishCards ? (dishCards.data?.items ?? []) : [];
  const visibleIngredients = shouldLoadIngredients ? (ingredients.data?.items ?? []) : [];
  const isPending =
    (shouldLoadDishCards && dishCards.isPending) ||
    (shouldLoadIngredients && ingredients.isPending);
  const hasError =
    (shouldLoadDishCards && dishCards.isError) || (shouldLoadIngredients && ingredients.isError);
  const resultCount = visibleDishCards.length + visibleIngredients.length;

  useEffect(() => {
    if (!isOpen) {
      return;
    }

    const closeOnOutsideClick = (event: MouseEvent) => {
      if (!pickerRef.current?.contains(event.target as Node)) {
        setIsOpen(false);
      }
    };

    document.addEventListener('mousedown', closeOnOutsideClick);
    return () => document.removeEventListener('mousedown', closeOnOutsideClick);
  }, [isOpen]);

  return (
    <div ref={pickerRef} className="relative">
      <button
        type="button"
        className="flex min-h-11 w-full items-center justify-between gap-3 border border-slate-400 bg-white px-3 py-2 text-left hover:bg-slate-50 focus:outline-none focus:ring-2 focus:ring-(--nf-brand) disabled:cursor-not-allowed disabled:border-slate-300 disabled:bg-slate-100 disabled:text-slate-500"
        aria-haspopup="listbox"
        aria-expanded={isOpen}
        disabled={disabled}
        onClick={() => {
          if (disabled) {
            return;
          }
          setQuery('');
          setIsOpen((current) => !current);
        }}
      >
        <span className="flex min-w-0 items-center gap-2">
          <Utensils className="size-4 shrink-0 text-slate-500" aria-hidden />
          <span className="truncate font-bold text-slate-950">
            {selectedItem?.name ?? 'Оберіть техкарту або продукт'}
          </span>
        </span>
        <ChevronDown className="size-4 shrink-0 text-slate-500" aria-hidden />
      </button>

      {isOpen ? (
        <div className="absolute left-0 right-0 z-30 mt-1 border border-slate-400 bg-white shadow-lg">
          <div className="border-b border-slate-200 p-2">
            <div className="mb-2 flex items-center gap-2 text-xs font-bold text-slate-600">
              <Filter className="size-4" aria-hidden />
              <span>Фільтр каталогу</span>
            </div>
            <div className="grid gap-1 sm:grid-cols-3">
              <CatalogFilterButton
                active={filter === 'dish_cards'}
                onClick={() => setFilter('dish_cards')}
              >
                Тільки страви
              </CatalogFilterButton>
              <CatalogFilterButton
                active={filter === 'products'}
                onClick={() => setFilter('products')}
              >
                Пром. вироб.
              </CatalogFilterButton>
              <CatalogFilterButton active={filter === 'all'} onClick={() => setFilter('all')}>
                Усі
              </CatalogFilterButton>
            </div>
          </div>
          <div className="flex items-center gap-2 p-1">
            <input
              autoFocus
              type="search"
              className="nf-input pl-8"
              placeholder="Пошук за назвою або номером ТК"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>
          <div className="max-h-64 overflow-y-auto py-1" role="listbox">
            {isPending ? (
              <div className="px-3 py-5 text-center">
                <LoadingSpinner label="Завантажуємо каталог…" />
              </div>
            ) : null}
            {hasError ? (
              <p className="px-3 py-5 text-center text-sm text-red-700">
                Не вдалося завантажити каталог.
              </p>
            ) : null}
            {visibleDishCards.length ? (
              <CatalogSectionTitle>Страви з ТК</CatalogSectionTitle>
            ) : null}
            {visibleDishCards.map((dishCard) => {
              const isSelected = selectedItem?.dish_card_id === dishCard.id;
              const canSelect = Boolean(dishCard.current_version_id);

              return (
                <button
                  key={`dish-card:${dishCard.id}`}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  disabled={!canSelect}
                  className="flex w-full items-start justify-between gap-3 px-3 py-2 text-left hover:bg-slate-100 disabled:cursor-not-allowed disabled:bg-slate-50 disabled:text-slate-400"
                  onClick={() => {
                    if (!canSelect) {
                      return;
                    }
                    onSelect({ kind: 'dish_card', dishCard });
                    setIsOpen(false);
                  }}
                >
                  <span className="min-w-0">
                    <span className="block truncate text-sm font-bold text-slate-900">
                      {dishCard.name}
                    </span>
                    <span className="mt-0.5 block text-xs text-slate-500">
                      ТК № {dishCard.card_number}
                      {dishCard.current_version_id ? '' : ' · немає поточної версії'}
                    </span>
                  </span>
                  {isSelected ? <Check className="mt-0.5 size-4 shrink-0" aria-hidden /> : null}
                </button>
              );
            })}
            {visibleIngredients.length ? (
              <CatalogSectionTitle>Інгредієнти / пром. вироб.</CatalogSectionTitle>
            ) : null}
            {visibleIngredients.map((ingredient) => {
              const isSelected =
                selectedItem?.kind === 'product' &&
                selectedItem.product_ingredient_id === ingredient.id;

              return (
                <button
                  key={`ingredient:${ingredient.id}`}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  className="flex w-full items-start justify-between gap-3 px-3 py-2 text-left hover:bg-slate-100"
                  onClick={() => {
                    onSelect({ kind: 'product', ingredient });
                    setIsOpen(false);
                  }}
                >
                  <span className="flex min-w-0 items-start gap-2">
                    <Package className="mt-0.5 size-4 shrink-0 text-slate-500" aria-hidden />
                    <span className="min-w-0">
                      <span className="block truncate text-sm font-bold text-slate-900">
                        {ingredient.name}
                      </span>
                      <span className="mt-0.5 block text-xs text-slate-500">
                        пром. вироб. · одиниця: {ingredient.unit}
                      </span>
                    </span>
                  </span>
                  {isSelected ? <Check className="mt-0.5 size-4 shrink-0" aria-hidden /> : null}
                </button>
              );
            })}
            {!isPending && !hasError && resultCount === 0 ? (
              <p className="px-3 py-5 text-center text-sm text-slate-500">
                За цим запитом нічого не знайдено.
              </p>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}

function CatalogFilterButton({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      className={`border px-2 py-1.5 text-xs font-bold ${
        active
          ? 'border-(--nf-brand) bg-emerald-50 text-emerald-900'
          : 'border-slate-300 bg-white text-slate-600 hover:bg-slate-50'
      }`}
      onClick={onClick}
    >
      {children}
    </button>
  );
}

function CatalogSectionTitle({ children }: { children: ReactNode }) {
  return (
    <p className="border-y border-slate-200 bg-slate-50 px-3 py-1.5 text-[11px] font-bold uppercase tracking-wide text-slate-500">
      {children}
    </p>
  );
}

function EditableDishCardNutrition({
  versionId,
  portions,
  onYieldChange,
  onVariantSelect,
}: {
  versionId: string;
  portions: MenuPortion[];
  onYieldChange: (portionIndex: number, value: string) => void;
  onVariantSelect?: (portionIndex: number, variant: PortionVariant, yieldAmount: string) => void;
}) {
  const version = useQuery(dishCardVersionQueryOptions(versionId));

  return (
    <NutritionSummary
      portions={portions}
      variants={version.data?.portion_variants ?? []}
      onYieldChange={onYieldChange}
      onVariantSelect={onVariantSelect}
    />
  );
}

function NutritionSummary({
  portions,
  variants = [],
  onYieldChange,
  onVariantSelect,
}: {
  portions: MenuPortion[];
  variants?: PortionVariant[];
  onYieldChange?: (portionIndex: number, value: string) => void;
  onVariantSelect?: (portionIndex: number, variant: PortionVariant, yieldAmount: string) => void;
}) {
  const hasMissingYield =
    Boolean(onYieldChange) &&
    portions.some((portion) => !isValidPortionYield(portion.yield_amount));
  const canSelectVariant = Boolean(onYieldChange && onVariantSelect && variants.length);

  const changeYield = (portion: MenuPortion, portionIndex: number, value: string) => {
    const resolution = canSelectVariant
      ? resolvePortionVariantForOutput(variants, value, portion.age_group, null)
      : null;
    if (resolution && !resolution.isScaled && onVariantSelect) {
      onVariantSelect(portionIndex, resolution.variant, value);
      return;
    }
    onYieldChange?.(portionIndex, value);
  };

  return (
    <div className="border border-slate-200 bg-slate-50 p-3">
      <p className="text-[11px] font-bold uppercase tracking-wide text-slate-500">КБЖВ</p>
      <div className="mt-1.5 space-y-1">
        {portions.map((portion, portionIndex) => (
          <div
            key={portion.age_group}
            className="flex flex-wrap items-center justify-between gap-2 text-xs"
          >
            <span className="font-bold text-slate-700">{AGE_GROUP_LABELS[portion.age_group]}</span>
            <span className="flex flex-wrap items-center justify-end gap-2 tabular-nums text-slate-600">
              {onYieldChange ? (
                <>
                  {canSelectVariant && onVariantSelect ? (
                    <PortionVariantSelect
                      variants={variants}
                      ageGroup={portion.age_group}
                      yieldAmount={portion.yield_amount}
                      preferredVariantId={portion.dish_card_portion_variant_id}
                      ariaLabel={`Варіант техкарти для ${AGE_GROUP_LABELS[portion.age_group]}`}
                      className="nf-input h-8 w-auto max-w-56 px-2 py-1"
                      onSelect={(variant) =>
                        onVariantSelect(portionIndex, variant, portion.yield_amount)
                      }
                    />
                  ) : null}
                  <label className="flex items-center gap-1">
                    <span>Вихід</span>
                    <input
                      type="text"
                      inputMode="decimal"
                      className="nf-input h-8 w-20 px-2 py-1"
                      aria-label={`Вихід для ${AGE_GROUP_LABELS[portion.age_group]}`}
                      aria-invalid={isValidPortionYield(portion.yield_amount) ? undefined : 'true'}
                      placeholder="напр. 250/20"
                      value={portion.yield_amount}
                      onChange={(event) => changeYield(portion, portionIndex, event.target.value)}
                    />
                  </label>
                </>
              ) : (
                `${portion.yield_amount} г`
              )}
              <span>{displayNutrition(portion)}</span>
              {portion.calculated_from ? (
                <span className="text-slate-500">
                  перераховано з {portion.calculated_from.yield_amount} г
                </span>
              ) : null}
            </span>
          </div>
        ))}
      </div>
      {hasMissingYield ? (
        <p className="nf-field-error" role="alert">
          {canSelectVariant
            ? 'Оберіть вихід з техкарти або вкажіть власний (наприклад, 250/20).'
            : 'Вкажіть вихід порції (наприклад, 250/20).'}{' '}
          Вихід попередньої страви не переноситься автоматично.
        </p>
      ) : null}
    </div>
  );
}

function isValidPortionYield(value: string): boolean {
  const amount = normalizeGramAmount(value);
  return amount !== null && amount > 0;
}

/**
 * Replaces a menu item with a dish card version.
 *
 * - Same card and version: no-op, the current portions stay as they are.
 * - Same card, another version: the dish is unchanged, so its yield is kept and only an exact
 *   output match picks the variant; otherwise the backend resolves it on save.
 * - Another card: the previous dish's yield never selects a variant. A variant is picked only
 *   when it is unambiguous (one variant for the portion's age group, or a single variant);
 *   otherwise the portion stays unresolved and the operator must enter the output.
 */
export function buildDishCardReplacement(
  currentItem: DailyMenuItem,
  dishCard: DishCard,
  version: DishCardVersion
): DailyMenuItem {
  const isSameDishCard =
    currentItem.kind === 'dish_card' && currentItem.dish_card_id === dishCard.id;

  if (isSameDishCard && currentItem.dish_card_version_id === version.id) {
    return currentItem;
  }

  return {
    ...currentItem,
    kind: 'dish_card',
    source_text: dishCard.source ?? null,
    recipe_card_number: dishCard.card_number,
    dish_card_id: dishCard.id,
    dish_card_version_id: version.id,
    product_ingredient_id: null,
    product_name_snapshot: null,
    name: dishCard.name,
    allergen_codes: [],
    portions: currentItem.portions.map((portion) =>
      isSameDishCard
        ? buildSameDishCardPortion(portion, version.portion_variants)
        : buildReplacementDishCardPortion(portion, version.portion_variants)
    ),
    is_school_customized: markReplacedItemAsCustomized(currentItem),
  };
}

function buildReplacementDishCardPortion(
  portion: MenuPortion,
  variants: PortionVariant[]
): MenuPortion {
  const variant = resolveReplacementPortionVariant(portion.age_group, variants);

  return {
    ...(variant
      ? applyPortionVariant(portion, variant, variant.output_grams)
      : withUnresolvedPortion(portion, '')),
    normative_contributions: [],
  };
}

function buildSameDishCardPortion(portion: MenuPortion, variants: PortionVariant[]): MenuPortion {
  const resolution = resolvePortionVariantForOutput(
    variants,
    portion.yield_amount,
    portion.age_group,
    portion.dish_card_portion_variant_id
  );

  return resolution && !resolution.isScaled
    ? applyPortionVariant(portion, resolution.variant, portion.yield_amount)
    : withUnresolvedPortion(portion, portion.yield_amount);
}

/**
 * Applies an explicitly chosen technical-card variant. A composite yield that already sums to
 * the variant's output (250/20 for 270) is kept as written; otherwise the variant output is used.
 */
export function applyPortionVariant(
  portion: MenuPortion,
  variant: PortionVariant,
  yieldAmount: string = portion.yield_amount
): MenuPortion {
  const keepsWrittenYield =
    normalizeGramAmount(yieldAmount) !== null &&
    normalizeGramAmount(yieldAmount) === normalizeGramAmount(variant.output_grams);

  return {
    ...portion,
    yield_amount: keepsWrittenYield ? yieldAmount : variant.output_grams,
    dish_card_portion_variant_id: variant.id,
    calculated_from: null,
    nutrition: {
      kcal: variant.nutrition.kcal,
      proteins: variant.nutrition.proteins,
      fats: variant.nutrition.fats,
      carbs: variant.nutrition.carbs,
    },
  };
}

/**
 * The operator typed an output. A dish portion drops its previous variant reference and
 * nutrition (the server resolves the typed output on save); a product drops its normative
 * contributions so they are recalculated for the new amount.
 */
export function applyPortionYield(
  item: DailyMenuItem,
  portion: MenuPortion,
  yieldAmount: string
): MenuPortion {
  if (item.kind === 'product') {
    return { ...portion, yield_amount: yieldAmount, normative_contributions: [] };
  }
  return withUnresolvedPortion(portion, yieldAmount);
}

function withUnresolvedPortion(portion: MenuPortion, yieldAmount: string): MenuPortion {
  return {
    ...portion,
    yield_amount: yieldAmount,
    dish_card_portion_variant_id: null,
    calculated_from: null,
    nutrition: { kcal: null, proteins: null, fats: null, carbs: null },
  };
}

function markReplacedItemAsCustomized(item: DailyMenuItem): boolean {
  return isSchoolAddedDailyMenuItem(item) ? Boolean(item.is_school_customized) : true;
}

/**
 * Replaces a menu item with an industrial product. A product has no technical-card variants,
 * so the previous dish's output is never carried over: the operator enters the amount.
 * Reselecting the same product is a no-op.
 */
export function buildProductMenuItem(
  currentItem: DailyMenuItem,
  ingredient: Ingredient
): DailyMenuItem {
  if (currentItem.kind === 'product' && currentItem.product_ingredient_id === ingredient.id) {
    return currentItem;
  }

  return {
    ...currentItem,
    kind: 'product',
    source_text: 'пром. вироб.',
    recipe_card_number: null,
    dish_card_id: null,
    dish_card_version_id: null,
    product_ingredient_id: ingredient.id,
    product_name_snapshot: ingredient.name,
    name: ingredient.name,
    allergen_codes: [],
    portions: currentItem.portions.map((portion) => ({
      ...withUnresolvedPortion(portion, ''),
      normative_contributions: [],
    })),
    is_school_customized: markReplacedItemAsCustomized(currentItem),
  };
}

export function createNewDailyMenuItem(day: DailyMenu, groups: SchoolGroup[]): DailyMenuItem {
  const maxPosition =
    day.items.length > 0 ? Math.max(...day.items.map((item) => item.position)) : 0;
  const activeGroups = groups.filter((group) => group.is_active);
  const relevantGroups = activeGroups.length > 0 ? activeGroups : groups;

  const standardOrder: Array<'6-11' | '11-14' | '14-18'> = ['6-11', '11-14', '14-18'];
  const dayAgeGroups = day.items.flatMap((item) =>
    item.portions.map((portion) => portion.age_group)
  );
  const groupAgeGroups = relevantGroups.map((group) => group.age_group);
  const allAgeGroups = Array.from(new Set([...dayAgeGroups, ...groupAgeGroups]));
  const sortedAgeGroups = (allAgeGroups.length > 0 ? allAgeGroups : standardOrder).sort(
    (left, right) => standardOrder.indexOf(left) - standardOrder.indexOf(right)
  );

  return {
    id: `${UNSAVED_ITEM_ID_PREFIX}${crypto.randomUUID()}`,
    position: maxPosition + 1,
    kind: 'dish_card',
    source_text: null,
    recipe_card_number: null,
    dish_card_id: null,
    dish_card_version_id: null,
    product_ingredient_id: null,
    product_name_snapshot: null,
    name: 'Нова позиція',
    allergen_codes: [],
    portions: sortedAgeGroups.map((ageGroup) => ({
      age_group: ageGroup,
      yield_amount: '',
      dish_card_portion_variant_id: null,
      calculated_from: null,
      nutrition: { kcal: null, proteins: null, fats: null, carbs: null },
    })),
    servings: relevantGroups.map((group) => ({
      school_group_id: group.id,
      age_group: group.age_group,
      children_count: getGroupChildrenCount(day, group.id) ?? 0,
    })),
    notes: null,
    is_school_added: true,
    is_school_customized: false,
  };
}

export function isSchoolAddedDailyMenuItem(item: DailyMenuItem): boolean {
  return Boolean(item.is_school_added || isUnsavedDailyMenuItem(item));
}

/** Schools set the output of dishes they added or replaced; template dishes keep theirs. */
export function canEditDailyMenuItemYield(item: DailyMenuItem): boolean {
  return isSchoolAddedDailyMenuItem(item) || Boolean(item.is_school_customized);
}

export function isUnsavedDailyMenuItem(item: DailyMenuItem): boolean {
  return item.id.startsWith(UNSAVED_ITEM_ID_PREFIX);
}

export function resequenceDayItemPositions(day: DailyMenu): DailyMenu {
  const sortedItems = [...day.items].sort((left, right) => left.position - right.position);
  return {
    ...day,
    items: sortedItems.map((item, index) => ({
      ...item,
      position: index + 1,
    })),
  };
}

function getTechnicalCardLabel(item: DailyMenuItem): string {
  return item.recipe_card_number
    ? `ТК № ${item.recipe_card_number}`
    : item.source_text?.trim() || 'ТК не вказана';
}

function displayNutrition(portion: MenuPortion): string {
  const nutrition = portion.nutrition;
  return [
    `${nutrition.kcal ?? '—'} ккал`,
    `Б ${nutrition.proteins ?? '—'}`,
    `Ж ${nutrition.fats ?? '—'}`,
    `В ${nutrition.carbs ?? '—'}`,
  ].join(' · ');
}

function normalizeChildrenCount(value: string): number {
  const digits = value.replace(/\D/g, '').slice(0, 6);
  return Math.min(Number(digits || 0), 100000);
}

export function sortDays(days: DailyMenu[]): DailyMenu[] {
  return [...days].sort(
    (left, right) => WEEKDAY_ORDER.indexOf(left.weekday) - WEEKDAY_ORDER.indexOf(right.weekday)
  );
}

export function buildDailyMenuUpdatePayload(
  days: DailyMenu[],
  serverDays: DailyMenu[] = []
): Omit<WeeklyMenuUpdatePayload, 'revision'> {
  const serverDayByWeekday = new Map(serverDays.map((day) => [day.weekday, day] as const));

  return {
    days: sortDays(days).map((localDay) => {
      const day =
        localDay.closed_at && serverDayByWeekday.has(localDay.weekday)
          ? serverDayByWeekday.get(localDay.weekday)!
          : localDay;

      return {
        not_served: Boolean(day.not_served),
        weekday: day.weekday,
        date: day.date,
        notes: day.notes,
        items: [...day.items]
          .sort((left, right) => left.position - right.position)
          .map((item) => ({
            ...(isUnsavedDailyMenuItem(item) ? {} : { id: item.id }),
            position: item.position,
            kind: item.kind,
            source_text: item.source_text,
            recipe_card_number: item.recipe_card_number,
            dish_card_id: item.dish_card_id,
            dish_card_version_id: item.dish_card_version_id,
            product_ingredient_id: item.product_ingredient_id,
            product_name_snapshot: item.product_name_snapshot,
            name: item.name,
            allergen_codes: item.allergen_codes,
            portions: item.portions,
            servings: item.servings,
            notes: item.notes,
            is_school_added: Boolean(item.is_school_added),
            is_school_customized: Boolean(item.is_school_customized),
          })),
      };
    }),
  };
}

export function resolveDayDate(menu: WeeklyMenu, day: DailyMenu): string {
  return resolveEffectiveDayDate(menu.starts_on, WEEKDAY_ORDER.indexOf(day.weekday), day.date);
}

export function formatMenuDate(value: string): string {
  const date = new Date(`${value}T00:00:00`);

  if (Number.isNaN(date.getTime())) {
    return value;
  }

  return new Intl.DateTimeFormat('uk-UA', {
    day: '2-digit',
    month: '2-digit',
  }).format(date);
}
function formatFullMenuDate(value: string): string {
  const date = new Date(`${value}T00:00:00`);

  if (Number.isNaN(date.getTime())) {
    return value;
  }

  return new Intl.DateTimeFormat('uk-UA', {
    day: '2-digit',
    month: 'long',
    year: 'numeric',
  }).format(date);
}
