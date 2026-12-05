import {ArrowUpRightIcon, RotateCwIcon, Trash2Icon} from 'lucide-react';
import {useState} from 'react';
import {Link, useNavigate, useParams} from 'react-router';
import {toast} from 'sonner';

import {useConfirm} from '~/components/confirm';
import {InstallDialog} from '~/components/install-dialog';
import {ModelPlanView} from '~/components/model-plan';
import {
  describePermission,
  isEnabled,
  ModuleStateBadge,
  ModuleTile,
} from '~/components/module-bits';
import {SchemaForm} from '~/components/schema-form';
import {useCrumbs} from '~/components/shell/crumbs';
import {EmptyState, QueryView} from '~/components/states';
import {Button} from '~/components/ui/button';
import {Card} from '~/components/ui/card';
import {Skeleton} from '~/components/ui/skeleton';
import {Tabs, TabsContent, TabsList, TabsTrigger} from '~/components/ui/tabs';
import {Tooltip} from '~/components/ui/tooltip';
import {
  useDisableModule,
  useModule,
  useModuleLogs,
  useModulePlan,
  useModuleSettings,
  useUninstallModule,
  useUpdateModuleSettings,
} from '~/data/queries';
import type {LogLine, Module} from '~/data/types';
import {cn} from '~/lib/utils';

const block = <Skeleton className="h-64 rounded-xl" />;

function SettingsTab({id}: {id: string}) {
  const settings = useModuleSettings(id);
  const update = useUpdateModuleSettings(id);
  return (
    <QueryView query={settings} skeleton={block}>
      {({schema, values}) =>
        Object.keys(schema.properties ?? {}).length === 0 ? (
          <EmptyState
            title="Nothing to configure"
            description="This module does not define any settings."
          />
        ) : (
          <Card className="max-w-2xl">
            <SchemaForm
              schema={schema}
              values={values}
              pending={update.isPending}
              onSubmit={next =>
                update.mutate(next, {
                  onSuccess: () => toast.success('Settings saved'),
                })
              }
            />
          </Card>
        )
      }
    </QueryView>
  );
}

function ModelsTab({id}: {id: string}) {
  const plan = useModulePlan(id);
  return (
    <QueryView query={plan} skeleton={block}>
      {data => (
        <div className="max-w-2xl">
          <ModelPlanView plan={data} />
        </div>
      )}
    </QueryView>
  );
}

function PermissionsTab({module}: {module: Module}) {
  if (module.permissions.length === 0) {
    return (
      <EmptyState
        title="No permissions"
        description="This module can only serve its own pages and API."
      />
    );
  }
  return (
    <Card className="max-w-2xl divide-y p-0">
      {module.permissions.map(permission => {
        const {label, detail} = describePermission(permission);
        return (
          <div key={permission} className="space-y-1 p-(--space-card)">
            <p className="font-medium">
              {label}{' '}
              <span className="ml-1 font-mono text-xs font-normal text-muted-foreground">
                {permission}
              </span>
            </p>
            <p className="text-muted-foreground">{detail}</p>
          </div>
        );
      })}
    </Card>
  );
}

const LEVEL_CLASS: Record<LogLine['level'], string> = {
  debug: 'text-muted-foreground',
  info: '',
  warning: 'text-warning',
  error: 'text-destructive',
};

function LogsTab({id}: {id: string}) {
  const logs = useModuleLogs(id);
  return (
    <QueryView query={logs} skeleton={block}>
      {lines =>
        lines.length === 0 ? (
          <EmptyState
            title="No logs yet"
            description="Lines appear here once the module has started."
          />
        ) : (
          <Card className="p-0">
            <div className="flex items-center justify-between border-b py-2.5 pr-2.5 pl-(--space-card)">
              <p className="text-muted-foreground">
                Latest {lines.length} lines
              </p>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => logs.refetch()}
                disabled={logs.isFetching}
              >
                <RotateCwIcon
                  className={cn(logs.isFetching && 'animate-spin')}
                />
                Refresh
              </Button>
            </div>
            <pre className="overflow-x-auto p-(--space-card) font-mono text-[0.8125rem] leading-6">
              {lines.map((line, index) => (
                <div key={index} className={LEVEL_CLASS[line.level]}>
                  <span className="text-muted-foreground">
                    {new Date(line.time).toLocaleTimeString('en', {
                      hour12: false,
                    })}
                  </span>{' '}
                  <span className="inline-block w-16 uppercase">
                    {line.level}
                  </span>
                  {line.message}
                </div>
              ))}
            </pre>
          </Card>
        )
      }
    </QueryView>
  );
}

function Detail({module}: {module: Module}) {
  const disable = useDisableModule();
  const uninstall = useUninstallModule();
  const confirm = useConfirm();
  const navigate = useNavigate();
  const [enabling, setEnabling] = useState(false);
  const enabled = isEnabled(module);
  const stuck = module.state === 'blocked' || module.state === 'failed';

  async function remove() {
    const confirmed = await confirm({
      title: `Uninstall ${module.name}?`,
      message:
        'Its code and environment are removed. Its data is kept, so installing it again picks up where you left off.',
      confirmLabel: 'Uninstall',
      destructive: true,
    });
    if (!confirmed) return;
    await uninstall.mutateAsync(module.id);
    toast.success(`${module.name} was uninstalled`);
    await navigate('/modules', {viewTransition: true});
  }

  return (
    <>
      <header className="mb-8 flex flex-wrap items-start gap-x-5 gap-y-6">
        <ModuleTile icon={module.icon} className="size-14 [&>svg]:size-6" />
        <div className="min-w-0 flex-1 basis-64 space-y-2">
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-[1.75rem] leading-tight font-semibold tracking-tight">
              {module.name}
            </h1>
            <ModuleStateBadge state={module.state} />
          </div>
          <p className="text-[0.9375rem] text-muted-foreground">
            {module.description}
          </p>
          <p className="truncate font-mono text-xs text-muted-foreground">
            {module.version} · {module.source}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {enabled ? (
            <>
              <Button
                variant="secondary"
                disabled={disable.isPending}
                onClick={() => disable.mutate(module.id)}
              >
                Disable
              </Button>
              {stuck ? (
                <Button onClick={() => setEnabling(true)}>Try again</Button>
              ) : (
                module.hasUi && (
                  <Button asChild>
                    <Link to={`/m/${module.id}`} viewTransition>
                      Open
                      <ArrowUpRightIcon />
                    </Link>
                  </Button>
                )
              )}
            </>
          ) : (
            <>
              <Tooltip label="Uninstall">
                <Button
                  variant="destructive-ghost"
                  size="icon"
                  aria-label="Uninstall"
                  disabled={uninstall.isPending}
                  onClick={remove}
                >
                  <Trash2Icon />
                </Button>
              </Tooltip>
              <Button
                disabled={module.state === 'installing'}
                onClick={() => setEnabling(true)}
              >
                Enable
              </Button>
            </>
          )}
        </div>
      </header>

      {module.reason && (
        <div
          role="status"
          className={cn(
            'mb-8 flex gap-3.5 rounded-xl border p-(--space-card)',
            module.state === 'failed'
              ? 'border-destructive/25 bg-destructive/5'
              : 'border-warning/30 bg-warning/5',
          )}
        >
          <span
            className={cn(
              'mt-1.5 size-2 shrink-0 rounded-full',
              module.state === 'failed' ? 'bg-destructive' : 'bg-warning',
            )}
          />
          <div className="space-y-1">
            <p className="font-medium">
              {module.state === 'failed'
                ? 'This module keeps stopping'
                : 'This module is waiting on a model'}
            </p>
            <p className="max-w-prose text-muted-foreground">{module.reason}</p>
          </div>
        </div>
      )}

      <Tabs defaultValue="settings">
        <TabsList>
          <TabsTrigger value="settings">Settings</TabsTrigger>
          <TabsTrigger value="models">Models</TabsTrigger>
          <TabsTrigger value="permissions">Permissions</TabsTrigger>
          <TabsTrigger value="logs">Logs</TabsTrigger>
        </TabsList>
        <TabsContent value="settings">
          <SettingsTab id={module.id} />
        </TabsContent>
        <TabsContent value="models">
          <ModelsTab id={module.id} />
        </TabsContent>
        <TabsContent value="permissions">
          <PermissionsTab module={module} />
        </TabsContent>
        <TabsContent value="logs">
          <LogsTab id={module.id} />
        </TabsContent>
      </Tabs>

      <InstallDialog
        open={enabling}
        onOpenChange={setEnabling}
        module={module}
      />
    </>
  );
}

export default function ModuleDetail() {
  const {id = ''} = useParams();
  const module = useModule(id);
  useCrumbs(
    {label: 'Modules', to: '/modules'},
    {label: module.data?.name ?? id},
  );
  return (
    <div className="page">
      <QueryView
        query={module}
        skeleton={
          <div className="space-y-8">
            <div className="flex gap-5">
              <Skeleton className="size-14 rounded-lg" />
              <div className="flex-1 space-y-3">
                <Skeleton className="h-8 w-56" />
                <Skeleton className="h-4 w-80 max-w-full" />
              </div>
            </div>
            {block}
          </div>
        }
      >
        {data => <Detail module={data} />}
      </QueryView>
    </div>
  );
}
