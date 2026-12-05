import {ModuleIcon} from '~/components/module-icon';
import {Spinner} from '~/components/form';
import {Badge} from '~/components/ui/badge';
import type {Module, ModuleState} from '~/data/types';
import {cn} from '~/lib/utils';

const STATES: Record<
  ModuleState,
  {label: string; variant: React.ComponentProps<typeof Badge>['variant']}
> = {
  installing: {label: 'Installing', variant: 'secondary'},
  disabled: {label: 'Disabled', variant: 'outline'},
  idle: {label: 'Idle', variant: 'secondary'},
  starting: {label: 'Starting', variant: 'secondary'},
  running: {label: 'Running', variant: 'success'},
  blocked: {label: 'Blocked', variant: 'warning'},
  failed: {label: 'Failed', variant: 'destructive'},
};

/** States in which a module can be opened. */
export function isEnabled(module: Module): boolean {
  return module.state !== 'disabled' && module.state !== 'installing';
}

export function ModuleStateBadge({state}: {state: ModuleState}) {
  const {label, variant} = STATES[state];
  const busy = state === 'installing' || state === 'starting';
  return (
    <Badge variant={variant}>
      {busy ? (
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
