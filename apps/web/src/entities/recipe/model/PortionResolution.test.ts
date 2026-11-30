import { describe, expect, it } from 'vitest';

import {
  findExactOutputVariants,
  formatPortionVariantLabel,
  resolvePortionVariantForOutput,
  resolveReplacementPortionVariant,
  scaleNutritionValue,
} from './PortionResolution';
import type { PortionVariant } from './Recipe';

function variant(
  id: string,
  portionGrams: string | null,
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

const casserole = [
  variant('c-120', '100', '120'),
  variant('c-140', '120', '140'),
  variant('c-170', '150', '170'),
  variant('c-240', '220', '240'),
  variant('c-270', '250', '270'),
];
const uzvar = ['100', '150', '180', '200'].map((output) => variant(`u-${output}`, output, output));

describe('resolvePortionVariantForOutput (explicit output policy)', () => {
  it('resolves the composite 250/20 to the 270 g output variant', () => {
    expect(resolvePortionVariantForOutput(casserole, '250/20', '11-14', null)).toMatchObject({
      variant: { id: 'c-270' },
      factor: 1,
      isScaled: false,
    });
  });

  it('resolves 200 to the 200 g uzvar variant', () => {
    expect(resolvePortionVariantForOutput(uzvar, '200', '11-14', null)).toMatchObject({
      variant: { id: 'u-200' },
      isScaled: false,
    });
  });

  it('never treats an entered output of 150 as the 150 g portion of the 170 g variant', () => {
    const resolution = resolvePortionVariantForOutput(casserole, '150', '11-14', null);

    expect(resolution?.variant.id).not.toBe('c-170');
    expect(resolution).toMatchObject({ variant: { id: 'c-140' }, isScaled: true });
    expect(resolution?.factor).toBeCloseTo(150 / 140);
  });

  it('ignores a stale preferred variant when another variant has the exact output', () => {
    expect(resolvePortionVariantForOutput(casserole, '250/20', '11-14', 'c-170')).toMatchObject({
      variant: { id: 'c-270' },
      isScaled: false,
    });
  });

  it('does not let a stale preferred variant become the scaling source', () => {
    expect(resolvePortionVariantForOutput(casserole, '260', '11-14', 'c-120')).toMatchObject({
      variant: { id: 'c-270' },
      isScaled: true,
    });
  });

  it('uses the preferred variant only to break ties between equal outputs', () => {
    const twins = [variant('a', '200', '200'), variant('b', '200', '200')];

    expect(resolvePortionVariantForOutput(twins, '200', '11-14', 'b')?.variant.id).toBe('b');
    expect(resolvePortionVariantForOutput(twins, '200', '11-14', null)?.variant.id).toBe('a');
  });

  it('prefers the age-group variant among equal outputs and scales within the age group', () => {
    const ageVariants = [
      variant('six', null, '200', '6-11'),
      variant('eleven', null, '200', '11-14'),
      variant('fourteen', null, '300', '14-18'),
    ];

    expect(resolvePortionVariantForOutput(ageVariants, '200', '11-14', null)?.variant.id).toBe(
      'eleven'
    );
    expect(resolvePortionVariantForOutput(ageVariants, '280', '11-14', null)).toMatchObject({
      variant: { id: 'eleven' },
      factor: 1.4,
      isScaled: true,
    });
  });

  it('returns nothing for an empty or invalid output', () => {
    expect(resolvePortionVariantForOutput(casserole, '', '11-14', 'c-170')).toBeNull();
    expect(resolvePortionVariantForOutput(casserole, 'abc', '11-14', null)).toBeNull();
    expect(findExactOutputVariants(casserole, '0')).toEqual([]);
  });
});

describe('resolveReplacementPortionVariant', () => {
  it('returns null for several generic variants instead of the first one', () => {
    expect(resolveReplacementPortionVariant('11-14', casserole)).toBeNull();
    expect(resolveReplacementPortionVariant('11-14', uzvar)).toBeNull();
  });

  it('picks a unique age-group variant or the only variant', () => {
    const ageVariants = [
      variant('six', null, '150', '6-11'),
      variant('eleven', null, '200', '11-14'),
    ];

    expect(resolveReplacementPortionVariant('11-14', ageVariants)?.id).toBe('eleven');
    expect(resolveReplacementPortionVariant('14-18', [casserole[4]])?.id).toBe('c-270');
  });
});

describe('formatting helpers', () => {
  it('labels outputs in Ukrainian and shows the portion mass only when it differs', () => {
    expect(formatPortionVariantLabel(casserole[4])).toBe('вихід 270 г · порція 250 г');
    expect(formatPortionVariantLabel(variant('x', '200', '200', '11-14'))).toBe(
      'вихід 200 г · 11-14 років'
    );
  });

  it('scales nutrition and keeps blanks blank', () => {
    expect(scaleNutritionValue('100', 1.5)).toBe('150');
    expect(scaleNutritionValue('12.5', 1)).toBe('12.5');
    expect(scaleNutritionValue(null, 2)).toBe('');
  });
});
