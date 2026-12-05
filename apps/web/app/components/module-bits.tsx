import {BadgeCheckIcon, BoxesIcon, RadioIcon, WrenchIcon} from 'lucide-react';

import {Art, ART_SCENES, cn, Progress, StatusDot} from '@bloom/ui';
import {BloomIcon} from '~/components/brand';
import {ModuleIcon} from '~/components/module-icon';
import type {Module} from '~/data/types';
import {formatBytes} from '~/lib/format';

/** States of a module an admin has turned on, whatever it is doing. */
export function isEnabled(module: Module): boolean {
  return !['disabled', 'installing', 'blocked'].includes(module.status);
}

/** States in which a module's UI can be opened. */
export function isUsable(module: Module): boolean {
  return ['idle', 'starting', 'running', 'crashed'].includes(module.status);
}

/** How far a `downloading` module's models are, 0–1, if known. */
function downloaded(module: Module): number | undefined {
  const {bytes_done: done = 0, bytes_total: total = 0} = module.download ?? {};
  return total > 0 ? done / total : undefined;
}

/**
 * A module's status, only when it is not healthy: a running or idle module
 * says nothing.
 */
export function ModuleStatus({
  module,
  className,
}: {
  module: Module;
  className?: string;
}) {
  const shared = {className};
  switch (module.status) {
    case 'starting':
      return <StatusDot state="pending" label="Starting" {...shared} />;
    case 'installing':
      return <StatusDot state="progress" label="Installing" {...shared} />;
    case 'downloading': {
      const share = downloaded(module);
      return (
        <StatusDot
          state="progress"
          label={
            share === undefined ? 'Downloading' : `${Math.floor(share * 100)}%`
          }
          {...shared}
        />
      );
    }
    case 'disabled':
      return <StatusDot state="off" label="Off" {...shared} />;
    case 'crashed':
      return <StatusDot state="warning" label="Restarting" {...shared} />;
    case 'blocked':
      return (
        <StatusDot
          state="warning"
          label={
            module.access_changes.length ? 'Wants more access' : 'Can’t run yet'
          }
          {...shared}
        />
      );
    case 'failed':
      return <StatusDot state="failed" label="Failed" {...shared} />;
    default:
      return null;
  }
}

/**
 * How far along the downloads a `downloading` module waits for are, as core
 * reports them on the module, so everyone sees it, not only admins.
 */
export function ModuleDownloadProgress({
  module,
  className,
}: {
  module: Module;
  className?: string;
}) {
  if (module.status !== 'downloading') return null;
  const {bytes_done: done = 0, bytes_total: total = 0} = module.download ?? {};
  return (
    <div className={cn('flex items-center gap-3', className)}>
      <Progress
        className="flex-1"
        value={total > 0 ? done / total : 0}
        label={`Downloading models for ${module.name}`}
      />
      <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
        {total > 0
          ? `${formatBytes(done)} of ${formatBytes(total)}`
          : 'Starting download'}
      </span>
    </div>
  );
}

/** A module's icon in its tile: the way modules are recognised. */
/** A module's icon on a tile; the Assistant wears the Bloom mark. */
export function ModuleTile({
  module,
  className,
}: {
  module: Pick<Module, 'id' | 'icon' | 'first_party'>;
  className?: string;
}) {
  return (
    <span
      className={cn(
        'flex size-9 shrink-0 items-center justify-center rounded-md bg-muted text-foreground [&>svg]:size-4.5',
        className,
      )}
    >
      {module.first_party && module.id === 'chat' ? (
        <BloomIcon />
      ) : (
        <ModuleIcon name={module.icon} />
      )}
    </span>
  );
}

/** Who made a module: the Bloom team, with its check, or its authors. */
export function ModuleAuthor({
  module,
  className,
}: {
  module: Module;
  className?: string;
}) {
  const github = module.source?.match(/github\.com[/:]([^/]+)/)?.[1];
  const names =
    module.authors.map(author => author.name).join(', ') ||
    github ||
    (module.source?.startsWith('/') ? 'From this machine' : 'Unknown author');
  return (
    <span
      className={cn(
        'flex min-w-0 items-center gap-1.5 text-[0.8125rem] text-muted-foreground',
        className,
      )}
    >
      {module.first_party ? (
        <>
          <BadgeCheckIcon className="size-3.5 shrink-0 text-foreground" />
          Bloom team
        </>
      ) : (
        <span className="truncate">{names}</span>
      )}
    </span>
  );
}

const PERMISSIONS: Record<
  string,
  {label: string; detail: string; icon: React.ComponentType}
> = {
  models: {
    label: 'Use models',
    detail: 'Runs models through Bloom. Never sees the files.',
    icon: BoxesIcon,
  },
  events: {
    label: 'Send events',
    detail: 'Tells your devices when something happens.',
    icon: RadioIcon,
  },
  tools: {
    label: 'Use tools',
    detail: 'Calls Bloom’s tools, asking you first when it changes things.',
    icon: WrenchIcon,
  },
};

export function describePermission(permission: string) {
  return (
    PERMISSIONS[permission] ?? {
      label: permission,
      detail: 'This dashboard doesn’t know this permission yet.',
      icon: WrenchIcon,
    }
  );
}

/**
 * A module's cover: its own scene for a first-party module, a painting
 * seeded by its id for anyone else's, so each one is told apart.
 */
export function ModuleArt({
  module,
  className,
  children,
}: {
  module: Module;
  className?: string;
  children?: React.ReactNode;
}) {
  const scene = ART_SCENES.find(({key}) => key === module.id)?.key;
  return (
    <Art
      scene={module.first_party ? scene : undefined}
      seed={module.id}
      className={className}
    >
      {children}
    </Art>
  );
}
