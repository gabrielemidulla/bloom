import {cn} from '../cn';

/** A filter chip, a 32 px pill: one of a set, or a toggle. */
function Chip({
  pressed,
  className,
  ...props
}: React.ComponentProps<'button'> & {pressed: boolean}) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      className={cn(
        'hit-area inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full border px-3.5 text-caption whitespace-nowrap text-muted-foreground transition-colors duration-(--duration-fast) hover:text-foreground [&_svg]:size-3.5',
        pressed &&
          'border-transparent bg-primary text-primary-foreground hover:text-primary-foreground',
        className,
      )}
      {...props}
    />
  );
}

export {Chip};
