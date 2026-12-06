import {
  GlobeIcon,
  GlobeLockIcon,
  HardDriveIcon,
  MemoryStickIcon,
  ShieldAlertIcon,
  TriangleAlertIcon,
} from 'lucide-react';

import {Button, cn, Spinner, useAdvanced} from '@bloom/ui';
import {describePermission} from '~/components/module-bits';
import {useCan, useEnableModule} from '~/data/queries';
import type {Module, SystemInfo} from '~/data/types';
import {formatMemory} from '~/lib/format';

interface Line {
  icon: React.ComponentType;
  text: React.ReactNode;
  loud?: boolean;
}

/** `*.example.com` as people say it; any other host as it is. */
const host = (name: string) =>
  name.startsWith('*.') ? `anything under ${name.slice(2)}` : name;

function list(items: string[]): string {
  return items.length < 2
    ? items.join('')
    : `${items.slice(0, -1).join(', ')} and ${items.at(-1)}`;
}

/**
 * What a module may do and reach, one plain sentence each. Its memory and
 * disk limits only for `advanced`: they are the machine's business.
 */
function lines(module: Module, advanced: boolean): Line[] {
  const permissions: Line[] = module.permissions.map(permission => {
    const {label, detail, icon} = describePermission(permission);
    return {
      icon,
      text: (
        <>
          <span className="font-medium">{label}.</span>{' '}
          <span className="text-muted-foreground">{detail}</span>
        </>
      ),
    };
  });
  const box = module.sandbox;
  if (!box) return permissions;
  const network: Line = box.network.includes('*')
    ? {icon: GlobeIcon, text: 'Can reach any public address', loud: true}
    : box.network.length
      ? {icon: GlobeIcon, text: `Can reach ${list(box.network.map(host))}`}
      : {icon: GlobeLockIcon, text: 'No network access'};
  if (!advanced) return [...permissions, network];
  return [
    ...permissions,
    network,
    {
      icon: MemoryStickIcon,
      text: `Up to ${formatMemory(box.memory_mb)} of memory`,
    },
    {
      icon: HardDriveIcon,
      text: `Up to ${formatMemory(box.disk_mb)} of storage`,
    },
  ];
}

/** A module's permissions and sandbox, as a list of sentences. */
export function AccessList({module}: {module: Module}) {
  const advanced = useAdvanced();
  // The warnings name the machinery; Simple gets what they mean.
  const warnings = !module.sandbox?.warnings.length
    ? []
    : advanced
      ? module.sandbox.warnings
      : ['It isn’t fully isolated from the rest of this machine.'];
  return (
    <>
      <ul className="grid gap-3">
        {lines(module, advanced).map((line, index) => (
          <li key={index} className="flex items-center gap-3">
            <span
              className={cn(
                'flex size-8 shrink-0 items-center justify-center rounded-md bg-muted [&_svg]:size-4',
                line.loud && 'bg-warning/12 text-warning',
              )}
            >
              <line.icon />
            </span>
            <p className={cn('min-w-0', line.loud && 'font-medium')}>
              {line.text}
            </p>
          </li>
        ))}
      </ul>
      {warnings.length > 0 && (
        <ul className="mt-4 space-y-1.5 rounded-xl bg-warning/10 px-4 py-3">
          {warnings.map(warning => (
            <li key={warning} className="flex gap-2.5">
              <TriangleAlertIcon className="mt-0.5 size-4 shrink-0 text-warning" />
              {warning}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/**
 * A module that asks for more than an admin approved: what, and the one
 * way to allow it. Core keeps it off until then.
 */
export function AccessChanges({
  module,
  compact,
  allow = true,
  className,
}: {
  module: Module;
  compact?: boolean;
  /** Offer to allow it here; false where another action turns it on. */
  allow?: boolean;
  className?: string;
}) {
  const manage = useCan('modules:manage');
  const enable = useEnableModule();
  if (module.access_changes.length === 0) return null;
  return (
    <div
      role="alert"
      className={cn(
        'relative z-10 rounded-xl bg-warning/10',
        compact ? 'px-3.5 py-3' : 'px-4 py-3.5',
        className,
      )}
    >
      <p className="flex items-center gap-2 font-medium">
        <ShieldAlertIcon className="size-4 shrink-0 text-warning" />
        Wants more access
      </p>
      <ul
        className={cn(
          'mt-1.5 space-y-0.5 pl-6 text-muted-foreground',
          compact && 'text-caption',
        )}
      >
        {module.access_changes.map(change => (
          <li key={change}>{change}</li>
        ))}
      </ul>
      {manage && allow && (
        <Button
          size="sm"
          className="mt-3 ml-6"
          disabled={enable.isPending}
          onClick={() => enable.mutate(module.id)}
        >
          {enable.isPending && <Spinner />}
          Allow and turn on
        </Button>
      )}
    </div>
  );
}

/** How much of the sandbox each tier enforces: a label and what it means. */
export const SANDBOX_TIERS: Record<
  SystemInfo['sandbox']['tier'],
  [string, string]
> = {
  full: ['Full', 'Each module gets its own user, files and network.'],
  filesystem: [
    'Filesystem only',
    'This kernel can’t limit a module to the hosts it declares.',
  ],
  uid: ['Users only', 'Each module gets its own user; files stay readable.'],
  unsandboxed: [
    'Unsandboxed (for development)',
    'Modules run as Bloom itself.',
  ],
};
