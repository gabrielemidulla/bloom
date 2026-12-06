import {cva, type VariantProps} from 'class-variance-authority';
import {Slot} from 'radix-ui';

import {cn} from '../cn';

const buttonVariants = cva(
  "hit-area inline-flex shrink-0 items-center justify-center gap-2 font-medium whitespace-nowrap transition-[color,background-color,border-color,opacity,transform] select-none active:scale-[0.98] disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        // Off, it steps back into the page rather than fading to a grey
        // that still reads as the one filled action.
        default:
          'bg-primary text-primary-foreground hover:bg-primary/88 disabled:bg-muted disabled:text-muted-foreground disabled:opacity-100',
        secondary:
          'border border-input/70 bg-background shadow-xs hover:bg-accent',
        ghost: 'hover:bg-accent',
        destructive: 'bg-destructive text-background hover:bg-destructive/88',
        'destructive-ghost': 'text-destructive hover:bg-destructive/10',
        link: 'underline-offset-4 hover:underline',
      },
      size: {
        default: 'h-10 rounded-full px-4.5',
        sm: 'h-8 rounded-full px-3.5 text-caption',
        lg: 'h-11 rounded-full px-6',
        icon: 'size-10 rounded-full',
        'icon-sm': 'size-8 rounded-full',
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
