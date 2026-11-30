import { normalizeGramAmount } from '@/shared/lib/Portion';

import type { PortionVariant } from './Recipe';

type AgeGroup = NonNullable<PortionVariant['age_group']>;

export type PortionVariantResolution = {
  variant: PortionVariant;
  factor: number;
  isScaled: boolean;
};

/**
 * Variant that may be applied automatically when a menu item gets a DIFFERENT technical card.
 * The previous dish's yield is deliberately not an input: it says nothing about the new dish.
 * Returns null when the operator has to choose the output explicitly.
 */
export function resolveReplacementPortionVariant(
  ageGroup: AgeGroup,
  variants: PortionVariant[]
): PortionVariant | null {
  const ageGroupMatches = variants.filter((variant) => variant.age_group === ageGroup);

  if (ageGroupMatches.length === 1) {
    return ageGroupMatches[0];
  }
  if (variants.length === 1) {
    return variants[0];
  }
  return null;
}

/** Variants whose output equals the entered yield (composite yields such as 250/20 are summed). */
export function findExactOutputVariants(
  variants: PortionVariant[],
  yieldAmount: string
): PortionVariant[] {
  const target = normalizeGramAmount(yieldAmount);
  if (target === null || target <= 0) {
    return [];
  }
  return variants.filter((variant) => normalizeGramAmount(variant.output_grams) === target);
}

/**
 * Mirrors the backend `resolve_portion_variant_for_output` policy used when menus are edited:
 * only outputs are compared (never `portion_grams`), a preferred variant ID only breaks ties
 * between equal outputs, and a missing output is scaled from the nearest output of the same
 * age group (or of the whole card when it has no age-specific variants).
 */
export function resolvePortionVariantForOutput(
  variants: PortionVariant[],
  yieldAmount: string,
  ageGroup: AgeGroup | null,
  preferredVariantId: string | null
): PortionVariantResolution | null {
  const target = normalizeGramAmount(yieldAmount);
  if (target === null || target <= 0) {
    return null;
  }

  const exact = findExactOutputVariants(variants, yieldAmount);
  if (exact.length) {
    const variant =
      exact.find((candidate) => candidate.id === preferredVariantId) ??
      exact.find((candidate) => ageGroup !== null && candidate.age_group === ageGroup) ??
      exact[0];
    return { variant, factor: 1, isScaled: false };
  }

  const candidates = variants
    .map((variant) => ({ variant, output: normalizeGramAmount(variant.output_grams) }))
    .filter(
      (candidate): candidate is { variant: PortionVariant; output: number } =>
        candidate.output !== null && candidate.output > 0
    );
  const sameAgeGroup = candidates.filter(
    (candidate) => ageGroup !== null && candidate.variant.age_group === ageGroup
  );
  const pool = (sameAgeGroup.length ? sameAgeGroup : candidates).sort(
    (left, right) =>
      Math.abs(left.output - target) - Math.abs(right.output - target) || right.output - left.output
  );
  const nearest = pool[0];
  if (!nearest) {
    return null;
  }

  return { variant: nearest.variant, factor: target / nearest.output, isScaled: true };
}

export function scaleNutritionValue(value: string | null | undefined, factor: number): string {
  const numericValue = Number(value);
  if (value === null || value === undefined || value === '' || !Number.isFinite(numericValue)) {
    return '';
  }
  if (factor === 1) {
    return value;
  }

  const scaled = Math.round((numericValue * factor + Number.EPSILON) * 100) / 100;
  return String(scaled);
}

/** Variants sorted for display: the portion's age group first, then by output. */
export function sortPortionVariantsForAgeGroup(
  variants: PortionVariant[],
  ageGroup: AgeGroup | null
): PortionVariant[] {
  return [...variants].sort((left, right) => {
    const leftOwn = ageGroup !== null && left.age_group === ageGroup ? 0 : 1;
    const rightOwn = ageGroup !== null && right.age_group === ageGroup ? 0 : 1;
    return (
      leftOwn - rightOwn ||
      (normalizeGramAmount(left.output_grams) ?? 0) - (normalizeGramAmount(right.output_grams) ?? 0)
    );
  });
}

export function formatPortionVariantLabel(variant: PortionVariant): string {
  const output = normalizeGramAmount(variant.output_grams);
  const portion = normalizeGramAmount(variant.portion_grams);
  const parts = [`вихід ${output ?? variant.output_grams} г`];

  if (portion !== null && portion !== output) {
    parts.push(`порція ${portion} г`);
  }
  if (variant.age_group) {
    parts.push(`${variant.age_group} років`);
  }
  return parts.join(' · ');
}
