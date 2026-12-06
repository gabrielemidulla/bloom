import {BanIcon, CheckIcon, HandIcon, LockIcon} from 'lucide-react';
import {ToggleGroup} from 'radix-ui';

import {cn} from '../cn';
import {Tooltip} from './tooltip';

type Decision = 'deny' | 'ask' | 'allow';

const OPTIONS = [
  {value: 'deny', label: 'Deny', icon: BanIcon},
  {value: 'ask', label: 'Ask', icon: HandIcon},
  {value: 'allow', label: 'Allow', icon: CheckIcon},
] as const;

/**
 * Deny, Ask or Allow: what the assistant may do with something. A choice
 * that is not available carries the reason in `locked`, shown with a lock
 * and as its tooltip.
 */
function DecisionControl({
  value,
  onChange,
  locked = {},
  label,
  className,
}: {
  value: Decision;
  onChange: (value: Decision) => void;
  locked?: Partial<Record<Decision, string>>;
  /** Names what is decided, for screen readers, e.g. `Use models`. */
  label: string;
  className?: string;
}) {
  return (
    <ToggleGroup.Root
      type="single"
      value={value}
      onValueChange={next => next && onChange(next as Decision)}
      aria-label={label}
      className={cn(
        'grid h-9 shrink-0 grid-cols-3 rounded-full bg-muted p-0.5',
        className,
      )}
    >
      {OPTIONS.map(option => {
        const reason = locked[option.value];
        const Icon = reason ? LockIcon : option.icon;
        return (
          <Tooltip key={option.value} label={reason}>
            {/* A disabled button gets no hover: the span carries the tooltip. */}
            <span className="flex">
              <ToggleGroup.Item
                value={option.value}
                disabled={reason !== undefined}
                aria-label={reason ? `${option.label}: ${reason}` : undefined}
                className={cn(
                  'hit-area flex flex-1 items-center justify-center gap-1.5 rounded-full px-3 text-caption font-medium text-muted-foreground transition-[color,background-color,box-shadow] duration-(--duration-fast) ease-out hover:text-foreground disabled:pointer-events-none disabled:opacity-45 [&_svg]:size-3.5',
                  'data-[state=on]:bg-foreground data-[state=on]:text-background data-[state=on]:shadow-xs',
                )}
              >
                <Icon aria-hidden />
                {option.label}
              </ToggleGroup.Item>
            </span>
          </Tooltip>
        );
      })}
    </ToggleGroup.Root>
  );
}

export {DecisionControl, type Decision};
