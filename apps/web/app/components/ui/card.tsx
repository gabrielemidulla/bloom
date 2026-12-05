import {cn} from '~/lib/utils';

function Card({className, ...props}: React.ComponentProps<'div'>) {
  return (
    <div
      className={cn(
        'rounded-xl border bg-card p-(--space-card) text-card-foreground shadow-xs',
        className,
      )}
      {...props}
    />
  );
}

function CardTitle({className, ...props}: React.ComponentProps<'h3'>) {
  return (
    <h3 className={cn('font-medium tracking-tight', className)} {...props} />
  );
}

function CardDescription({className, ...props}: React.ComponentProps<'p'>) {
  return <p className={cn('text-muted-foreground', className)} {...props} />;
}

export {Card, CardDescription, CardTitle};
