import {ModuleIcon} from '~/components/module-icon';
import {Spinner} from '~/components/form';
import {Badge} from '~/components/ui/badge';
import {Progress} from '~/components/ui/progress';
import type {Module, ModuleState} from '~/data/types';
import {formatBytes} from '~/lib/format';
import {cn} from '~/lib/utils';

const STATES: Record<
  ModuleState,
  {label: string; variant: React.ComponentProps<typeof Badge>['variant']}
> = {
  installing: {label: 'Installing', variant: 'secondary'},
  disabled: {label: 'Disabled', variant: 'outline'},
  downloading: {label: 'Downloading', variant: 'secondary'},
  idle: {label: 'Idle', variant: 'secondary'},
  starting: {label: 'Starting', variant: 'secondary'},
  running: {label: 'Running', variant: 'success'},
  crashed: {label: 'Restarting', variant: 'warning'},
  blocked: {label: 'Blocked', variant: 'warning'},
  failed: {label: 'Failed', variant: 'destructive'},
};

const BUSY: ModuleState[] = ['installing', 'downloading', 'starting'];

/** States of a module an admin has turned on, whatever it is doing. */
export function isEnabled(module: Module): boolean {
  return !['disabled', 'installing', 'blocked'].includes(module.status);
}

/** States in which a module's UI can be opened. */
export function isUsable(module: Module): boolean {
  return ['idle', 'starting', 'running', 'crashed'].includes(module.status);
}

export function ModuleStateBadge({state}: {state: ModuleState}) {
  const {label, variant} = STATES[state];
  return (
    <Badge variant={variant}>
      {BUSY.includes(state) ? (
        <Spinner className="size-3" />
      ) : (
        state !== 'disabled' && (
          <span className="size-1.5 rounded-full bg-current" />
        )
      )}
      {label}
    </Badge>
  );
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
    <div className={cn('space-y-2', className)}>
      {total > 0 && (
        <div className="flex items-center gap-3">
          <Progress
            className="flex-1"
            value={done / total}
            label={`Downloading models for ${module.name}`}
          />
          <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
            {formatBytes(done)} of {formatBytes(total)}
          </span>
        </div>
      )}
      <p className="text-[0.8125rem] text-muted-foreground">
        {module.status_reason}
      </p>
    </div>
  );
}

export function ModuleTile({
  icon,
  className,
}: {
  icon: string;
  className?: string;
}) {
  return (
    <span
      className={cn(
        'flex size-11 shrink-0 items-center justify-center rounded-lg bg-secondary text-secondary-foreground',
        className,
      )}
    >
      <ModuleIcon name={icon} className="size-5" />
    </span>
  );
}

const PERMISSIONS: Record<string, {label: string; detail: string}> = {
  models: {
    label: 'Use models',
    detail:
      'Run inference through Bloom on the models its slots are bound to. It never sees the model files.',
  },
  events: {
    label: 'Send events',
    detail: 'Tell the dashboard and your devices when something happens.',
  },
};

export function describePermission(permission: string) {
  return (
    PERMISSIONS[permission] ?? {
      label: permission,
      detail: 'A permission this version of the dashboard does not describe.',
    }
  );
}
