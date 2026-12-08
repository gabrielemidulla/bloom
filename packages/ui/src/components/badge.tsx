import {cva, type VariantProps} from 'class-variance-authority';

import {cn} from '../cn';

const badgeVariants = cva(
  'inline-flex h-6 shrink-0 items-center gap-1.5 rounded-full px-2.5 text-xs font-medium whitespace-nowrap [&_svg]:size-3',
  {
    variants: {
      variant: {
        default: 'bg-primary text-primary-foreground',
        secondary: 'bg-secondary text-secondary-foreground',
        outline: 'border text-muted-foreground',
        success: 'bg-success/12 text-success',
        // A state that is done and good, such as a key that is set; an
        // icon, if any, is its first child.
        'success-solid': 'bg-success-solid text-success-solid-foreground',
        warning: 'bg-warning/14 text-warning',
        destructive: 'bg-destructive/10 text-destructive',
      },
    },
    defaultVariants: {variant: 'secondary'},
  },
);

function Badge({
  className,
  variant,
  ...props
}: React.ComponentProps<'span'> & VariantProps<typeof badgeVariants>) {
  return (
    <span className={cn(badgeVariants({variant}), className)} {...props} />
  );
}

export {Badge};
