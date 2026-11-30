'use client';

import {
  formatPortionVariantLabel,
  resolvePortionVariantForOutput,
  sortPortionVariantsForAgeGroup,
} from '../model/PortionResolution';
import type { PortionVariant } from '../model/Recipe';

/**
 * Lets the operator pick one of the technical card's outputs. The free-text output field next
 * to it stays authoritative, so custom and composite yields (e.g. 250/20) remain possible.
 */
export function PortionVariantSelect({
  variants,
  ageGroup,
  yieldAmount,
  preferredVariantId,
  disabled = false,
  ariaLabel,
  className = 'nf-input',
  onSelect,
}: {
  variants: PortionVariant[];
  ageGroup: NonNullable<PortionVariant['age_group']>;
  yieldAmount: string;
  preferredVariantId: string | null;
  disabled?: boolean;
  ariaLabel: string;
  className?: string;
  onSelect: (variant: PortionVariant) => void;
}) {
  if (!variants.length) {
    return null;
  }

  const resolution = resolvePortionVariantForOutput(
    variants,
    yieldAmount,
    ageGroup,
    preferredVariantId
  );
  const selectedId = resolution && !resolution.isScaled ? resolution.variant.id : '';
  const placeholder = !yieldAmount.trim()
    ? 'Оберіть вихід з техкарти'
    : resolution?.isScaled
      ? 'Власний вихід (перерахунок)'
      : 'Вихід не розпізнано';

  return (
    <select
      aria-label={ariaLabel}
      className={className}
      value={selectedId}
      disabled={disabled}
      onChange={(event) => {
        const variant = variants.find((candidate) => candidate.id === event.target.value);
        if (variant) {
          onSelect(variant);
        }
      }}
    >
      {selectedId ? null : (
        <option value="" disabled>
          {placeholder}
        </option>
      )}
      {sortPortionVariantsForAgeGroup(variants, ageGroup).map((variant) => (
        <option key={variant.id} value={variant.id}>
          {formatPortionVariantLabel(variant)}
        </option>
      ))}
    </select>
  );
}
