import {initials} from '~/lib/format';
import {cn} from '~/lib/utils';

function Avatar({name, className}: {name: string; className?: string}) {
  return (
    <span
      aria-hidden
      className={cn(
        'flex size-8 shrink-0 items-center justify-center rounded-full bg-primary text-xs font-medium text-primary-foreground',
        className,
      )}
    >
      {initials(name)}
    </span>
  );
}

export {Avatar};
