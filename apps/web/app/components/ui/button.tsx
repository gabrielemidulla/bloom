import {cva, type VariantProps} from 'class-variance-authority';
import {Slot} from 'radix-ui';

import {cn} from '~/lib/utils';

const buttonVariants = cva(
  "inline-flex shrink-0 items-center justify-center gap-2 font-medium whitespace-nowrap transition-[color,background-color,border-color,opacity,transform] select-none active:scale-[0.98] disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default: 'bg-primary text-primary-foreground hover:bg-primary/88',
        secondary:
          'border border-input/70 bg-background shadow-xs hover:bg-accent',
        ghost: 'hover:bg-accent',
        destructive: 'bg-destructive text-background hover:bg-destructive/88',
        'destructive-ghost': 'text-destructive hover:bg-destructive/10',
        link: 'underline-offset-4 hover:underline',
      },
      size: {
        default: 'h-10 rounded-lg px-4',
        sm: 'h-8 rounded-md px-3 text-[0.8125rem]',
        lg: 'h-11 rounded-lg px-5',
        icon: 'size-10 rounded-lg',
        'icon-sm': 'size-8 rounded-md',
      },
    },
    defaultVariants: {variant: 'default', size: 'default'},
  },
);

function Button({
  className,
  variant,
  size,
  asChild = false,
  type = 'button',
  ...props
}: React.ComponentProps<'button'> &
  VariantProps<typeof buttonVariants> & {asChild?: boolean}) {
  const Comp = asChild ? Slot.Root : 'button';
  return (
    <Comp
      type={asChild ? undefined : type}
      className={cn(buttonVariants({variant, size}), className)}
      {...props}
    />
  );
}

export {Button, buttonVariants};
