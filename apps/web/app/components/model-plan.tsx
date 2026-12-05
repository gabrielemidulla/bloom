import {CheckIcon, DownloadIcon, MinusIcon, XIcon} from 'lucide-react';

import {Badge, cn, Tooltip} from '@bloom/ui';
import {capability} from '~/components/capability';
import type {ModelPlan, PlanSlot} from '~/data/types';
import {formatBytes, formatMemory} from '~/lib/format';

function SlotStatus({slot}: {slot: PlanSlot}) {
  if (slot.status === 'ready') {
    return (
      <Badge variant="outline">
        <CheckIcon />
        Ready
      </Badge>
    );
  }
  if (slot.status === 'download') {
    return (
      <Badge variant="secondary">
        <DownloadIcon />
        {formatBytes(slot.download_bytes)}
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

/** `cuda:0` → `GPU`, `cpu` → `CPU`: where it runs, as people say it. */
export function deviceName(device: string | null): string {
  if (!device) return 'Elsewhere';
  if (device.startsWith('cuda') || device.startsWith('metal')) return 'GPU';
  if (device === 'cpu') return 'CPU';
  return device;
}

/** `transcriber` → `Transcriber`: a slot named for a person. */
const slotName = (slot: string) =>
  slot.charAt(0).toUpperCase() + slot.slice(1).replaceAll('_', ' ');

function SlotRow({slot}: {slot: PlanSlot}) {
  const {label, icon: Icon} = capability(slot.capability);
  const satisfied = slot.status !== 'unsatisfied';
  const facts = satisfied
    ? [
        deviceName(slot.device),
        slot.memory_mb !== null && formatMemory(slot.memory_mb),
        slot.license?.spdx,
        slot.shared_with.length > 0 &&
          `Shared with ${slot.shared_with.length} other${
            slot.shared_with.length > 1 ? 's' : ''
          }`,
      ].filter(Boolean)
    : [slot.reason];
  return (
    <li className="flex items-center gap-4 py-3.5">
      <Tooltip label={label}>
        <span
          tabIndex={0}
          className={cn(
            'flex size-9 shrink-0 items-center justify-center rounded-md bg-muted',
            !satisfied && 'text-muted-foreground',
          )}
        >
          <Icon className="size-4" />
        </span>
      </Tooltip>
      <div className="min-w-0 flex-1">
        <p className="truncate font-medium">
          {satisfied
            ? (slot.model_name ?? slot.model ?? slot.external)
            : 'No model fits this machine'}
          <span className="ml-2 font-normal text-muted-foreground">
            {slotName(slot.slot)}
            {!slot.required && ' · optional'}
          </span>
        </p>
        <p
          className={cn(
            'text-[0.8125rem] break-words text-muted-foreground',
            !satisfied && 'text-destructive',
          )}
        >
          {facts.join(' · ')}
        </p>
      </div>
      <SlotStatus slot={slot} />
    </li>
  );
}

/**
 * The dry run from `POST /plan`: for each model slot, what will run here, on
 * which device, what must be downloaded and under which licence, or why not.
 */
function ModelPlanView({plan}: {plan: ModelPlan}) {
  if (plan.slots.length === 0) {
    return <p className="text-muted-foreground">It doesn’t use any models.</p>;
  }
  return (
    <div>
      <ul className="divide-y">
        {plan.slots.map(slot => (
          <SlotRow key={slot.slot} slot={slot} />
        ))}
      </ul>
      <p className="flex flex-wrap justify-between gap-x-6 gap-y-1 border-t pt-3.5 text-[0.8125rem]">
        <span className="font-medium">
          {plan.download_bytes > 0
            ? `${formatBytes(plan.download_bytes)} to download`
            : 'Nothing to download'}
        </span>
        {plan.disk_free_bytes !== null && (
          <span className="text-muted-foreground">
            {formatBytes(plan.disk_free_bytes)} free on disk
          </span>
        )}
      </p>
    </div>
  );
}

export {ModelPlanView};
