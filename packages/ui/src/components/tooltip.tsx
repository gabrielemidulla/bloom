import {Tooltip as TooltipPrimitive} from 'radix-ui';

const TooltipProvider = TooltipPrimitive.Provider;

/** A small label on hover or focus. `label` empty renders just the child. */
function Tooltip({
  label,
  side = 'top',
  children,
}: {
  label?: React.ReactNode;
  side?: 'top' | 'right' | 'bottom' | 'left';
  children: React.ReactNode;
}) {
  if (!label) return children;
  return (
    <TooltipPrimitive.Root>
      <TooltipPrimitive.Trigger asChild>{children}</TooltipPrimitive.Trigger>
      <TooltipPrimitive.Portal>
        <TooltipPrimitive.Content
          side={side}
          sideOffset={8}
          className="z-50 max-w-64 rounded-md bg-primary px-2.5 py-1.5 text-xs text-primary-foreground motion-enter data-[state=closed]:motion-exit"
        >
          {label}
        </TooltipPrimitive.Content>
      </TooltipPrimitive.Portal>
    </TooltipPrimitive.Root>
  );
}

export {Tooltip, TooltipProvider};
