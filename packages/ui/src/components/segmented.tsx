import type {LucideIcon} from 'lucide-react';
import {isValidElement} from 'react';

import {cn} from '../cn';

const STEP: Record<string, number> = {
  ArrowLeft: -1,
  ArrowUp: -1,
  ArrowRight: 1,
  ArrowDown: 1,
};

/**
 * One of a few choices, side by side in a pill: a theme, a mode. 280 px,
 * the full width on a phone. A radio group: one tab stop, the arrows choose.
 * An option's icon is a Lucide icon, or an element such as a `BrandLogo`.
 */
function Segmented<T extends string>({
  options,
  value,
  onChange,
  className,
  ...props
}: {
  options: ReadonlyArray<{
    value: T;
    label: string;
    icon?: LucideIcon | React.ReactElement;
  }>;
  value: T;
  onChange: (value: T) => void;
  className?: string;
} & Pick<React.ComponentProps<'div'>, 'aria-label' | 'aria-labelledby'>) {
  return (
    <div
      role="radiogroup"
      className={cn('flex w-full rounded-full bg-muted p-1 sm:w-70', className)}
      onKeyDown={event => {
        const step = STEP[event.key];
        if (!step) return;
        event.preventDefault();
        const at = options.findIndex(option => option.value === value);
        const next = (at + step + options.length) % options.length;
        onChange(options[next].value);
        event.currentTarget
          .querySelectorAll<HTMLButtonElement>('[role=radio]')
          [next].focus();
      }}
      {...props}
    >
      {options.map(option => (
        <button
          key={option.value}
          type="button"
          role="radio"
          aria-checked={value === option.value}
          tabIndex={value === option.value ? 0 : -1}
          onClick={() => value !== option.value && onChange(option.value)}
          className={cn(
            'hit-area flex h-8 flex-1 items-center justify-center gap-1.5 rounded-full text-caption text-muted-foreground transition-colors duration-(--duration-fast) ease-out hover:text-foreground [&>svg]:size-4',
            value === option.value &&
              'bg-background font-medium text-foreground shadow-xs',
          )}
        >
          {isValidElement(option.icon)
            ? option.icon
            : option.icon && <option.icon aria-hidden />}
          {option.label}
        </button>
      ))}
    </div>
  );
}

export {Segmented};
