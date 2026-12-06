import {Switch as SwitchPrimitive} from 'radix-ui';

import {cn} from '../cn';

function Switch({
  className,
  ...props
}: React.ComponentProps<typeof SwitchPrimitive.Root>) {
  return (
    <SwitchPrimitive.Root
      className={cn(
        'hit-area inline-flex h-6 w-10 shrink-0 items-center rounded-full bg-input p-0.5 transition-colors disabled:pointer-events-none disabled:opacity-50 data-[state=checked]:bg-primary',
        className,
      )}
      {...props}
    >
      <SwitchPrimitive.Thumb className="size-5 rounded-full bg-background shadow-xs transition-transform duration-(--duration-base) data-[state=checked]:translate-x-4" />
    </SwitchPrimitive.Root>
  );
}

export {Switch};
