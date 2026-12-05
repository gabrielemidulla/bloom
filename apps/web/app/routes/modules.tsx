import {
  ArrowUpRightIcon,
  CheckIcon,
  DownloadIcon,
  LayoutGridIcon,
  PlusIcon,
  SearchIcon,
  TriangleAlertIcon,
  WrenchIcon,
} from 'lucide-react';
import {useState} from 'react';
import {Link, useSearchParams} from 'react-router';

import {EmptyState} from '@bloom/ui/page';
import {
  Button,
  cn,
  Input,
  Skeleton,
  Switch,
  Tooltip,
  useAdvanced,
} from '@bloom/ui';
import {capability} from '~/components/capability';
import {AccessChanges, useInstallBlocked} from '~/components/access';
import {InstallDialog} from '~/components/install-dialog';
import {
  isEnabled,
  isUsable,
  ModuleArt,
  ModuleAuthor,
  ModuleDownloadProgress,
  ModuleStatus,
  ModuleTile,
} from '~/components/module-bits';
import {TopBarActions, useCrumbs} from '~/components/shell/crumbs';
import {QueryView} from '~/components/states';
import {
  useCan,
  useDisableModule,
  useModulePlan,
  useModules,
} from '~/data/queries';
import type {Module} from '~/data/types';
import {formatBytes} from '~/lib/format';

/** What enabling it would take here: nothing, a download, or too much. */
function FitLine({module}: {module: Module}) {
  const plan = useModulePlan(module.id).data;
  if (!plan) return <Skeleton className="h-4 w-24" />;
  if (!plan.can_enable) {
    return (
      <span className="flex items-center gap-1.5 text-warning">
        <TriangleAlertIcon className="size-3.5" />
        Too large for this machine
      </span>
    );
  }
  if (plan.download_bytes > 0) {
    return (
      <span className="flex items-center gap-1.5">
        <DownloadIcon className="size-3.5" />
        Needs {formatBytes(plan.download_bytes)}
      </span>
    );
  }
  return (
    <span className="flex items-center gap-1.5">
      <CheckIcon className="size-3.5" />
      Ready
    </span>
  );
}

/** What a module needs, as icons: its kinds of model, and tools. */
function Needs({module}: {module: Module}) {
  const kinds = [...new Set(module.models.map(slot => slot.capability))];
  return (
    <span className="flex items-center gap-1">
      {kinds.map(kind => {
        const {label, icon: Icon} = capability(kind);
        return (
          <Tooltip key={kind} label={`Uses a ${label.toLowerCase()} model`}>
            <span
              tabIndex={0}
              className="relative flex size-6 items-center justify-center rounded-full bg-muted"
            >
              <Icon className="size-3.5" />
            </span>
          </Tooltip>
        );
      })}
      {module.permissions.includes('tools') && (
        <Tooltip label="Uses Bloom’s tools">
          <span
            tabIndex={0}
            className="relative flex size-6 items-center justify-center rounded-full bg-muted"
          >
            <WrenchIcon className="size-3.5" />
          </span>
        </Tooltip>
      )}
    </span>
  );
}

function ModuleCard({
  module,
  onEnable,
}: {
  module: Module;
  onEnable: (module: Module) => void;
}) {
  const manage = useCan('modules:manage');
  const disable = useDisableModule();
  // A failed module isn't on, whether its install or its process failed:
  // turning it on tries again.
  const enabled = isEnabled(module) && module.status !== 'failed';
  const openable = isUsable(module) && module.has_ui;
  return (
    <li className="group relative flex flex-col overflow-hidden rounded-2xl border bg-card shadow-xs transition-[border-color,box-shadow] hover:border-foreground/15 hover:shadow-sm">
      <ModuleArt module={module} className="aspect-[16/7] w-full" />
      <div className="relative flex flex-1 flex-col gap-3 px-5 pb-5">
        <ModuleTile
          module={module}
          className="-mt-6 size-11 rounded-lg border-4 border-card bg-muted box-content [&>svg]:size-5"
        />
        <div className="space-y-1">
          <div className="flex items-center justify-between gap-3">
            <Link
              to={`/modules/${module.id}`}
              viewTransition
              className="truncate text-[0.9375rem] font-medium after:absolute after:inset-0 after:rounded-2xl"
            >
              {module.name}
            </Link>
            <ModuleStatus module={module} />
          </div>
          <ModuleAuthor module={module} />
        </div>
        <p className="line-clamp-2 text-muted-foreground">
          {module.description}
        </p>
        <AccessChanges module={module} compact />
        <div className="mt-auto flex min-h-8 items-center justify-between gap-3 pt-1 text-[0.8125rem] text-muted-foreground">
          {module.status === 'downloading' ? (
            <ModuleDownloadProgress module={module} className="flex-1" />
          ) : module.access_changes.length ? (
            <span />
          ) : module.status === 'failed' || module.status === 'blocked' ? (
            <span className="line-clamp-1 text-foreground/80">
              {module.status_reason}
            </span>
          ) : (
            <>
              <Needs module={module} />
              {manage && !enabled && <FitLine module={module} />}
            </>
          )}
          {manage ? (
            <Switch
              className="relative z-10"
              aria-label={`Turn ${module.name} ${enabled ? 'off' : 'on'}`}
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
          ) : (
            openable && (
              <Button asChild size="sm" variant="secondary" className="z-10">
                <Link to={`/m/${module.id}`} viewTransition>
                  Open
                  <ArrowUpRightIcon />
                </Link>
              </Button>
            )
          )}
        </div>
      </div>
    </li>
  );
}

const GRID = 'grid gap-4 sm:grid-cols-2 lg:grid-cols-3';

const skeleton = (
  <ul className={GRID}>
    {[1, 2, 3].map(card => (
      <li key={card} className="overflow-hidden rounded-2xl border">
        <Skeleton className="aspect-[16/7] rounded-none" />
        <div className="space-y-3 p-5">
          <Skeleton className="h-4 w-32" />
          <Skeleton className="h-4 w-48" />
          <Skeleton className="h-4 w-full" />
        </div>
      </li>
    ))}
  </ul>
);

const KINDS = ['chat', 'stt', 'tts', 'embed', 'image'] as const;

export default function Modules() {
  useCrumbs({label: 'Modules'});
  const manage = useCan('modules:manage');
  const modules = useModules();
  const [params, setParams] = useSearchParams();
  const [enabling, setEnabling] = useState<Module>();
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState<string>();
  const blocked = useInstallBlocked();
  // Installing from a Git URL or a path is Advanced; Simple turns on what
  // ships with Bloom.
  const advanced = useAdvanced();
  const install = manage && advanced;
  const installing = install && !blocked && params.has('install');

  const setInstalling = (open: boolean) =>
    setParams(open ? {install: ''} : {}, {replace: true});
  const present = KINDS.filter(name =>
    modules.data?.some(module =>
      module.models.some(slot => slot.capability === name),
    ),
  );

  return (
    <div className="page">
      {install && (
        <TopBarActions>
          <Tooltip label={blocked}>
            {/* A disabled button gets no pointer events: its tooltip would never show. */}
            <span tabIndex={blocked ? 0 : undefined}>
              <Button
                size="sm"
                disabled={blocked !== undefined}
                onClick={() => setInstalling(true)}
              >
                <PlusIcon />
                Install from Git
              </Button>
            </span>
          </Tooltip>
        </TopBarActions>
      )}
      <QueryView query={modules} skeleton={skeleton}>
        {list => {
          const words = query.trim().toLowerCase();
          const shown = list.filter(
            module =>
              (!kind || module.models.some(slot => slot.capability === kind)) &&
              `${module.name} ${module.description}`
                .toLowerCase()
                .includes(words),
          );
          return list.length === 0 ? (
            <EmptyState
              icon={<LayoutGridIcon />}
              title="No modules yet"
              description="Modules add features to Bloom."
              action={
                install &&
                (blocked ? (
                  <p className="max-w-sm text-muted-foreground">{blocked}</p>
                ) : (
                  <Button onClick={() => setInstalling(true)}>
                    <PlusIcon />
                    Install from Git
                  </Button>
                ))
              }
            />
          ) : (
            <>
              <div className="mb-6 flex flex-wrap items-center gap-2">
                <div className="relative w-full sm:w-64">
                  <SearchIcon className="pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2 text-muted-foreground" />
                  <Input
                    type="search"
                    aria-label="Search modules"
                    placeholder="Search"
                    value={query}
                    onChange={event => setQuery(event.target.value)}
                    className="rounded-full pl-10"
                  />
                </div>
                {present.length > 1 && (
                  <div
                    role="group"
                    aria-label="Filter by kind"
                    className="flex flex-wrap gap-1.5"
                  >
                    {[undefined, ...present].map(name => (
                      <button
                        key={name ?? 'all'}
                        type="button"
                        aria-pressed={kind === name}
                        onClick={() => setKind(name)}
                        className={cn(
                          'h-8 rounded-full border px-3.5 text-[0.8125rem] text-muted-foreground transition-colors hover:text-foreground',
                          kind === name &&
                            'border-foreground bg-foreground text-background hover:text-background',
                        )}
                      >
                        {name ? capability(name).label : 'All'}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              {shown.length === 0 ? (
                <EmptyState
                  icon={<SearchIcon />}
                  title="No modules match"
                  description="Try another word, or show all of them."
                  action={
                    <Button
                      variant="secondary"
                      onClick={() => {
                        setQuery('');
                        setKind(undefined);
                      }}
                    >
                      Show all
                    </Button>
                  }
                />
              ) : (
                <ul className={GRID}>
                  {shown.map(module => (
                    <ModuleCard
                      key={module.id}
                      module={module}
                      onEnable={setEnabling}
                    />
                  ))}
                </ul>
              )}
            </>
          );
        }}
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
