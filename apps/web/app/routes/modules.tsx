import {ChevronRightIcon, PlusIcon} from 'lucide-react';
import {useState} from 'react';
import {Link, useSearchParams} from 'react-router';

import {InstallDialog} from '~/components/install-dialog';
import {
  isEnabled,
  ModuleDownloadProgress,
  ModuleStateBadge,
  ModuleTile,
} from '~/components/module-bits';
import {useCrumbs} from '~/components/shell/crumbs';
import {EmptyState, PageHeader, QueryView} from '~/components/states';
import {Button} from '~/components/ui/button';
import {Card} from '~/components/ui/card';
import {Skeleton} from '~/components/ui/skeleton';
import {Switch} from '~/components/ui/switch';
import {useDisableModule, useIsAdmin, useModules} from '~/data/queries';
import type {Module} from '~/data/types';

function ModuleRow({
  module,
  onEnable,
}: {
  module: Module;
  onEnable: (module: Module) => void;
}) {
  const admin = useIsAdmin();
  const disable = useDisableModule();
  const enabled = isEnabled(module);
  return (
    <li className="relative flex items-start gap-4 p-(--space-card) transition-colors hover:bg-accent/40 sm:items-center">
      <ModuleTile icon={module.icon} />
      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
          <Link
            to={`/modules/${module.id}`}
            viewTransition
            className="font-medium after:absolute after:inset-0"
          >
            {module.name}
          </Link>
          <span className="text-xs text-muted-foreground">
            {module.version}
          </span>
          <ModuleStateBadge state={module.status} />
        </div>
        <p className="text-muted-foreground">{module.description}</p>
        {module.status === 'downloading' ? (
          <ModuleDownloadProgress module={module} className="max-w-md pt-1" />
        ) : (
          module.status_reason && (
            <p className="max-w-prose pt-1 text-[0.8125rem] break-words text-foreground/80">
              {module.status_reason}
            </p>
          )
        )}
      </div>
      <div className="relative flex h-11 items-center gap-3">
        {admin && (
          <Switch
            aria-label={`Enable ${module.name}`}
            checked={enabled}
            disabled={
              module.status === 'installing' ||
              module.manifest_errors.length > 0 ||
              disable.isPending
            }
            onCheckedChange={checked =>
              checked ? onEnable(module) : disable.mutate(module.id)
            }
          />
        )}
        <ChevronRightIcon className="pointer-events-none size-4 text-muted-foreground max-sm:hidden" />
      </div>
    </li>
  );
}

const skeleton = (
  <Card className="divide-y p-0">
    {[1, 2, 3, 4].map(row => (
      <div key={row} className="flex items-center gap-4 p-(--space-card)">
        <Skeleton className="size-11 rounded-lg" />
        <div className="flex-1 space-y-2.5">
          <Skeleton className="h-4 w-36" />
          <Skeleton className="h-4 w-64 max-w-full" />
        </div>
      </div>
    ))}
  </Card>
);

export default function Modules() {
  useCrumbs({label: 'Modules'});
  const admin = useIsAdmin();
  const modules = useModules();
  const [params, setParams] = useSearchParams();
  const [enabling, setEnabling] = useState<Module>();
  const installing = admin && params.has('install');

  const setInstalling = (open: boolean) =>
    setParams(open ? {install: ''} : {}, {replace: true});
  const installButton = admin && (
    <Button onClick={() => setInstalling(true)}>
      <PlusIcon />
      Install module
    </Button>
  );

  return (
    <div className="page">
      <PageHeader
        title="Modules"
        description={
          admin
            ? 'Features you add to Bloom. Each one runs as its own process and asks Bloom for the models it needs.'
            : 'Features added to this Bloom. Admins install and enable them.'
        }
        action={installButton}
      />
      <QueryView query={modules} skeleton={skeleton}>
        {list =>
          list.length === 0 ? (
            <EmptyState
              title="Nothing installed yet"
              description={
                admin
                  ? 'Install a module from a git repository or a folder on this machine. You will see which models it needs before it is enabled.'
                  : 'An admin can install modules from a git repository or a folder on this machine.'
              }
              action={installButton}
            />
          ) : (
            <Card className="overflow-hidden p-0">
              <ul className="divide-y">
                {list.map(module => (
                  <ModuleRow
                    key={module.id}
                    module={module}
                    onEnable={setEnabling}
                  />
                ))}
              </ul>
            </Card>
          )
        }
      </QueryView>

      <InstallDialog open={installing} onOpenChange={setInstalling} />
      <InstallDialog
        open={enabling !== undefined}
        onOpenChange={() => setEnabling(undefined)}
        module={enabling}
      />
    </div>
  );
}
