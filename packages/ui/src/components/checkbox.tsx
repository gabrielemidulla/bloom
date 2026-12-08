import {CheckIcon} from 'lucide-react';
import {Checkbox as CheckboxPrimitive} from 'radix-ui';

import {cn} from '../cn';

/** A box to tick, for one of several choices that may all hold at once. */
function Checkbox({
  className,
  ...props
}: React.ComponentProps<typeof CheckboxPrimitive.Root>) {
  return (
    <CheckboxPrimitive.Root
      className={cn(
        'hit-area peer inline-flex size-4.5 shrink-0 items-center justify-center rounded-(--radius-mark) border border-input bg-background transition-colors duration-(--duration-fast) outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 data-[state=checked]:border-primary data-[state=checked]:bg-primary data-[state=checked]:text-primary-foreground',
        className,
      )}
      {...props}
    >
      <CheckboxPrimitive.Indicator>
        <CheckIcon className="size-3.5" strokeWidth={3} />
      </CheckboxPrimitive.Indicator>
    </CheckboxPrimitive.Root>
  );
}

export {Checkbox};
