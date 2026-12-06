import type {LucideIcon} from 'lucide-react';

import {cn} from '../cn';

/**
 * One of a few choices, side by side in a pill: a theme, a mode. 280 px,
 * the full width on a phone.
 */
function Segmented<T extends string>({
  options,
  value,
  onChange,
  className,
  ...props
}: {
  options: ReadonlyArray<{value: T; label: string; icon?: LucideIcon}>;
  value: T;
  onChange: (value: T) => void;
  className?: string;
} & Pick<React.ComponentProps<'div'>, 'aria-label' | 'aria-labelledby'>) {
  return (
    <div
      role="radiogroup"
      className={cn('flex w-full rounded-full bg-muted p-1 sm:w-70', className)}
      {...props}
    >
      {options.map(option => (
        <button
          key={option.value}
          type="button"
          role="radio"
          aria-checked={value === option.value}
          onClick={() => value !== option.value && onChange(option.value)}
          className={cn(
            'hit-area flex h-8 flex-1 items-center justify-center gap-1.5 rounded-full text-caption text-muted-foreground transition-colors duration-(--duration-fast) ease-out hover:text-foreground [&_svg]:size-4',
            value === option.value &&
              'bg-primary font-medium text-primary-foreground hover:text-primary-foreground',
          )}
        >
          {option.icon && <option.icon aria-hidden />}
          {option.label}
        </button>
      ))}
    </div>
  );
}

export {Segmented};
