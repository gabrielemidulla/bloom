import {cn} from '../cn';

/** `Ada Lovelace` → `AL`. */
function initials(name: string): string {
  return name
    .split(/\s+/)
    .slice(0, 2)
    .map(part => part[0]?.toUpperCase() ?? '')
    .join('');
}

function Avatar({name, className}: {name: string; className?: string}) {
  return (
    <span
      aria-hidden
      className={cn(
        'flex size-8 shrink-0 items-center justify-center rounded-full bg-muted text-xs font-medium text-foreground',
        className,
      )}
    >
      {initials(name)}
    </span>
  );
}

export {Avatar};
