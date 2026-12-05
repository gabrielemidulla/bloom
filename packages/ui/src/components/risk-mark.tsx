import {EyeIcon, PencilIcon, Trash2Icon} from 'lucide-react';

import {cn} from '../cn';
import {Tooltip} from './tooltip';

type Risk = 'read' | 'write' | 'destructive';

const RISKS = {
  read: {icon: EyeIcon, label: 'Reads'},
  write: {icon: PencilIcon, label: 'Changes'},
  destructive: {icon: Trash2Icon, label: 'Deletes'},
};

/** What a tool does to your things: reads them, changes them, or deletes. */
function RiskMark({
  risk,
  showLabel = false,
  className,
}: {
  risk: Risk;
  /** Says it in a word beside the icon; otherwise in a tooltip. */
  showLabel?: boolean;
  className?: string;
}) {
  const {icon: Icon, label} = RISKS[risk];
  const mark = (
    <span
      role={showLabel ? undefined : 'img'}
      aria-label={showLabel ? undefined : label}
      className={cn(
        'inline-flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground [&_svg]:size-4 [&_svg]:stroke-[1.75]',
        risk === 'destructive' && 'text-destructive',
        className,
      )}
    >
      <Icon aria-hidden />
      {showLabel && label}
    </span>
  );
  return showLabel ? mark : <Tooltip label={label}>{mark}</Tooltip>;
}

export {RiskMark, type Risk};
