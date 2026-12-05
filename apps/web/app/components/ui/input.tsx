import {cn} from '~/lib/utils';

const fieldClass =
  'w-full min-w-0 rounded-lg border border-input bg-background px-3.5 shadow-xs transition-[border-color,box-shadow] placeholder:text-muted-foreground hover:border-foreground/30 focus-visible:border-foreground focus-visible:outline-none focus-visible:ring-3 focus-visible:ring-ring/10 disabled:pointer-events-none disabled:opacity-50 aria-invalid:border-destructive';

function Input({className, ...props}: React.ComponentProps<'input'>) {
  return <input className={cn(fieldClass, 'h-10', className)} {...props} />;
}

function Textarea({className, ...props}: React.ComponentProps<'textarea'>) {
  return (
    <textarea
      className={cn(fieldClass, 'min-h-24 py-2.5', className)}
      {...props}
    />
  );
}

export {Input, Textarea};
