import {CheckIcon, DownloadIcon, MinusIcon, XIcon} from 'lucide-react';

import {CAPABILITIES} from '~/components/capability';
import {Badge} from '~/components/ui/badge';
import type {ModelPlan, PlanSlot} from '~/data/types';
import {formatBytes} from '~/lib/format';
import {cn} from '~/lib/utils';

function SlotStatus({slot}: {slot: PlanSlot}) {
  if (slot.status === 'ready') {
    return (
      <Badge variant="success">
        <CheckIcon />
        Ready
      </Badge>
    );
  }
  if (slot.status === 'download') {
    return (
      <Badge variant="default">
        <DownloadIcon />
        {formatBytes(slot.downloadBytes)}
      </Badge>
    );
  }
  return slot.required ? (
    <Badge variant="destructive">
      <XIcon />
      Can’t run
    </Badge>
  ) : (
    <Badge variant="outline">
      <MinusIcon />
      Skipped
    </Badge>
  );
}

function Fact({label, children}: {label: string; children: React.ReactNode}) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="mt-0.5 break-words">{children}</dd>
    </div>
  );
}

function SlotRow({slot}: {slot: PlanSlot}) {
  const {label, icon: Icon} = CAPABILITIES[slot.capability];
  const satisfied = slot.status !== 'unsatisfied';
  return (
    <li className="flex gap-4 p-4 sm:p-5">
      <span
        className={cn(
          'flex size-10 shrink-0 items-center justify-center rounded-lg bg-secondary',
          !satisfied && 'text-muted-foreground',
        )}
      >
        <Icon className="size-[1.125rem]" />
      </span>
      <div className="min-w-0 flex-1 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
          <div className="min-w-0">
            <p className="text-xs text-muted-foreground">
              <span className="font-mono">{slot.slot}</span> · {label}
              {!slot.required && ' · optional'}
            </p>
            <p className="mt-1 font-medium">
              {satisfied ? (
                <>
                  {slot.model}{' '}
                  <span className="font-normal text-muted-foreground">
                    {slot.variant}
                  </span>
                </>
              ) : (
                'No model fits this machine'
              )}
            </p>
          </div>
          <SlotStatus slot={slot} />
        </div>
        {satisfied ? (
          <>
            <dl className="grid grid-cols-3 gap-4">
              <Fact label="Runs on">{slot.device}</Fact>
              <Fact label="Memory">{formatBytes(slot.memoryBytes)}</Fact>
              <Fact label="License">{slot.license}</Fact>
            </dl>
            {slot.sharedWith.length > 0 && (
              <p className="text-[0.8125rem] text-muted-foreground">
                Already loaded for{' '}
                <span className="font-mono">{slot.sharedWith[0]}</span>
                {slot.sharedWith.length > 1 &&
                  ` and ${slot.sharedWith.length - 1} more`}
                . Shared, so it takes no extra memory.
              </p>
            )}
          </>
        ) : (
          <p className="text-[0.8125rem] text-muted-foreground">
            {slot.reason}
          </p>
        )}
      </div>
    </li>
  );
}

/**
 * The dry run from `POST /plan`: for each model slot, what will run here, on
 * which device, what must be downloaded and under which licence, or why not.
 */
function ModelPlanView({plan}: {plan: ModelPlan}) {
  if (plan.slots.length === 0) {
    return (
      <p className="rounded-xl border p-5 text-muted-foreground">
        This module does not use any models.
      </p>
    );
  }
  return (
    <div className="overflow-hidden rounded-xl border">
      <ul className="divide-y">
        {plan.slots.map(slot => (
          <SlotRow key={slot.slot} slot={slot} />
        ))}
      </ul>
      <p className="flex flex-wrap justify-between gap-x-6 gap-y-1 border-t bg-muted/50 px-5 py-3.5 text-[0.8125rem]">
        <span className="font-medium">
          {plan.downloadBytes > 0
            ? `${formatBytes(plan.downloadBytes)} to download`
            : 'Nothing to download'}
        </span>
        <span className="text-muted-foreground">
          {formatBytes(plan.freeDiskBytes)} free on disk
        </span>
      </p>
    </div>
  );
}

export {ModelPlanView};
