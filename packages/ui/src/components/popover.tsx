import {Popover as PopoverPrimitive} from 'radix-ui';

import {cn} from '../cn';

const Popover = PopoverPrimitive.Root;
const PopoverTrigger = PopoverPrimitive.Trigger;
/** What the panel is placed beside, when not its trigger. */
const PopoverAnchor = PopoverPrimitive.Anchor;

/**
 * A panel beside what opened it, for settings tuned while what they change
 * stays in view; it closes itself, so it has no "Done".
 */
function PopoverContent({
  className,
  sideOffset = 8,
  ...props
}: React.ComponentProps<typeof PopoverPrimitive.Content>) {
  return (
    <PopoverPrimitive.Portal>
      <PopoverPrimitive.Content
        sideOffset={sideOffset}
        collisionPadding={12}
        className={cn(
          'z-50 max-h-(--radix-popover-content-available-height) w-90 max-w-[calc(100vw-1.5rem)] origin-(--radix-popover-content-transform-origin) overflow-y-auto rounded-(--radius-card) border bg-popover p-4 text-popover-foreground shadow-(--shadow-overlay) outline-none data-[state=closed]:motion-exit data-[state=closed]:zoom-out-[0.97] data-[state=open]:motion-enter data-[state=open]:zoom-in-[0.97]',
          className,
        )}
        {...props}
      />
    </PopoverPrimitive.Portal>
  );
}

export {Popover, PopoverAnchor, PopoverContent, PopoverTrigger};
