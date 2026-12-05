import {CloudIcon} from 'lucide-react';

import {cn} from '../cn';
import {Tooltip} from './tooltip';

/**
 * Says that what a cloud model is sent leaves this machine, and for whom.
 * Shown in Simple and Advanced alike: consent is never Advanced-only.
 */
function LeavesMachine({
  provider,
  host,
  className,
}: {
  /** The provider's name, e.g. `OpenAI`. */
  provider: string;
  /** Where requests go, e.g. `api.openai.com`. */
  host?: string;
  className?: string;
}) {
  const label = (
    <span
      tabIndex={host ? 0 : undefined}
      className={cn(
        'inline-flex min-w-0 items-center gap-1.5 text-caption text-muted-foreground',
        className,
      )}
    >
      <CloudIcon aria-hidden className="size-3.5 shrink-0" />
      <span className="truncate">Leaves this machine · {provider}</span>
    </span>
  );
  return host ? <Tooltip label={`Sent to ${host}`}>{label}</Tooltip> : label;
}

export {LeavesMachine};
