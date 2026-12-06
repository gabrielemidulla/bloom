import {CheckIcon, DownloadIcon, MinusIcon, XIcon} from 'lucide-react';

import {
  Advanced,
  Badge,
  cn,
  LeavesMachine,
  MakerLogo,
  Tooltip,
  useAdvanced,
} from '@bloom/ui';
import {capability} from '~/components/capability';
import {useCatalog} from '~/data/queries';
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

/**
 * One slot. Simple says what runs and where; Advanced adds the maker, the
 * slot's name, memory, licence and sharing.
 */
function SlotRow({slot}: {slot: PlanSlot}) {
  const advanced = useAdvanced();
  const {label, icon: Icon} = capability(slot.capability);
  const satisfied = slot.status !== 'unsatisfied';
  const local = useCatalog().data?.models.find(item => item.id === slot.model);
  const model = slot.remote
    ? {
        name: slot.remote.name,
        logo: slot.remote.logo,
        maker: {name: slot.remote.provider_name},
      }
    : local;
  const facts = !satisfied
    ? [slot.reason]
    : advanced
      ? [
          deviceName(slot.device),
          slot.memory_mb !== null && formatMemory(slot.memory_mb),
          slot.license?.spdx,
          slot.shared_with.length > 0 &&
            `Shared with ${slot.shared_with.length} other${
              slot.shared_with.length > 1 ? 's' : ''
            }`,
        ].filter(Boolean)
      : [
          slot.device
            ? `Runs on the ${deviceName(slot.device)}`
            : 'Runs elsewhere',
        ];
  return (
    <li className="flex items-center gap-4 py-3.5">
      <Tooltip label={label}>
        {advanced && satisfied && model ? (
          <span
            role="img"
            aria-label={label}
            className="flex rounded-(--radius-item)"
          >
            <MakerLogo model={model} />
          </span>
        ) : (
          <span
            role="img"
            aria-label={label}
            className={cn(
              'flex size-10 shrink-0 items-center justify-center rounded-(--radius-item) bg-muted',
              !satisfied && 'text-muted-foreground',
            )}
          >
            <Icon className="size-4" />
          </span>
        )}
      </Tooltip>
      <div className="min-w-0 flex-1">
        <p className="truncate font-medium">
          {satisfied
            ? (slot.remote?.name ?? slot.model_name ?? slot.model)
            : 'No model fits this machine'}
          <Advanced
            fallback={
              !slot.required && (
                <span className="ml-2 font-normal text-muted-foreground">
                  Optional
                </span>
              )
            }
          >
            <span className="ml-2 font-normal text-muted-foreground">
              {slotName(slot.slot)}
              {!slot.required && ' · optional'}
            </span>
          </Advanced>
        </p>
        {satisfied && slot.remote ? (
          <LeavesMachine
            provider={slot.remote.provider_name}
            host={slot.remote.host}
          />
        ) : (
          <p
            className={cn(
              'text-caption break-words text-muted-foreground',
              !satisfied && 'text-destructive',
            )}
          >
            {facts.join(' · ')}
          </p>
        )}
      </div>
      <SlotStatus slot={slot} />
    </li>
  );
}

/**
 * The dry run from `POST /plan`: for each model slot, what will run here, on
 * which device, what must be downloaded and under which licence, or why not.
 * Without `slots`, only the total and whether it fits: Simple's install.
 */
function ModelPlanView({
  plan,
  slots = true,
}: {
  plan: ModelPlan;
  slots?: boolean;
}) {
  const advanced = useAdvanced();
  if (plan.slots.length === 0) {
    return <p className="text-muted-foreground">It doesn’t use any models.</p>;
  }
  // With nothing to fetch, the disk is not news, except to who tends it.
  const footer = advanced || plan.download_bytes > 0;
  return (
    <div>
      {slots ? (
        <ul className="divide-y">
          {plan.slots.map(slot => (
            <SlotRow key={slot.slot} slot={slot} />
          ))}
        </ul>
      ) : (
        // Why it can't run is said below the plan, where it is decided.
        plan.can_enable && (
          <p className="pb-1.5">Bloom picked models that fit this machine.</p>
        )
      )}
      {footer && (
        <p
          className={cn(
            'flex flex-wrap justify-between gap-x-6 gap-y-1 text-caption',
            slots && 'border-t pt-3.5',
          )}
        >
          <span className="font-medium">
            {plan.download_bytes > 0
              ? `Downloads ${formatBytes(plan.download_bytes)}`
              : 'Nothing to download'}
          </span>
          {plan.disk_free_bytes !== null && (
            <span className="text-muted-foreground">
              {formatBytes(plan.disk_free_bytes)} free on disk
            </span>
          )}
        </p>
      )}
    </div>
  );
}

export {ModelPlanView};
