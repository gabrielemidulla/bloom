import {LoaderCircleIcon} from 'lucide-react';

import {cn} from '../cn';

/**
 * The one way to say how something is doing. Healthy says nothing, so this
 * only appears for the exceptions: `progress` (downloading, installing,
 * with a percentage in `label`), `pending` (starting), `off`, `warning`
 * and `failed`.
 */
function StatusDot({
  state,
  label,
  className,
}: {
  state: 'progress' | 'pending' | 'off' | 'warning' | 'failed';
  label: string;
  className?: string;
}) {
  return (
    <span
      className={cn(
        'inline-flex shrink-0 items-center gap-1.5 text-xs font-medium whitespace-nowrap text-muted-foreground tabular-nums',
        state === 'failed' && 'text-destructive',
        state === 'warning' && 'text-warning',
        className,
      )}
    >
      {state === 'progress' ? (
        <LoaderCircleIcon className="size-3.5 animate-spin" />
      ) : (
        state !== 'off' && (
          <span
            className={cn(
              'size-1.5 rounded-full bg-current',
              state === 'pending' && 'animate-pulse',
            )}
          />
        )
      )}
      {label}
    </span>
  );
}

export {StatusDot};
