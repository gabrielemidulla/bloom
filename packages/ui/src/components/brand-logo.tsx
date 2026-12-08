import {cn} from '../cn';
import {MARKS, type BrandName} from './marks';

// Padding is fixed per size: a percentage would follow the parent's width.
// Small tiles keep little of it, or the mark is too small to recognise.
const SIZES = {
  20: 'size-5 rounded-sm p-0.5',
  36: 'size-9 rounded-md p-1.5',
  64: 'size-16 rounded-xl p-3.5',
};

/**
 * Another product's logo in a neutral tile, so every mark gets the same
 * frame and the colourful ones stay contained: an app that connects to
 * Bloom, a connector's server, the graphics card. Always show the
 * product's name in text beside it: the logo alone is decoration. A model
 * or a cloud provider takes `ModelMark` instead.
 */
function BrandLogo({
  name,
  size = 36,
  className,
}: {
  name: BrandName;
  /** 20 inline, 36 in rows, 64 on cards. */
  size?: 20 | 36 | 64;
  className?: string;
}) {
  const {
    Mark,
    inset,
  }: {Mark: (typeof MARKS)[BrandName]['Mark']; inset?: string} = MARKS[name];
  return (
    <span
      data-brand={name}
      className={cn(
        'inline-flex shrink-0 items-center justify-center border bg-card',
        SIZES[size],
        className,
      )}
    >
      <Mark aria-hidden className={cn('size-full', size === 20 && inset)} />
    </span>
  );
}

/** The product's name, for a logo's caption. */
const brandLabel = (name: BrandName): string => MARKS[name].label;

export {BrandLogo, brandLabel, type BrandName};
