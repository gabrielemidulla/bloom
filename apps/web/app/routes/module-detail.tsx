import {
  ArrowUpRightIcon,
  BoxesIcon,
  BracesIcon,
  CircleAlertIcon,
  CopyIcon,
  EllipsisIcon,
  InfoIcon,
  RotateCwIcon,
  ShieldCheckIcon,
  SlidersHorizontalIcon,
  TerminalIcon,
  Trash2Icon,
  UsersIcon,
  WrenchIcon,
} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';
import {Link, useNavigate, useParams} from 'react-router';
import {toast} from 'sonner';

import {
  Advanced,
  BrandLogo,
  Button,
  changedAdvanced,
  cn,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  RiskMark,
  SchemaForm,
  Skeleton,
  Switch,
  useAdvanced,
  useConfirm,
} from '@bloom/ui';
import {SectionLabel} from '@bloom/ui/page';
import {AccessChanges, AccessList, SANDBOX_TIERS} from '~/components/access';
import {InstallDialog} from '~/components/install-dialog';
import {ModelPlanView} from '~/components/model-plan';
import {
  isEnabled,
  isUsable,
  ModuleArt,
  ModuleAuthor,
  ModuleDownloadProgress,
  ModuleStatus,
  ModuleTile,
} from '~/components/module-bits';
import {CopyButton} from '~/components/settings/parts';
import {useCrumbs} from '~/components/shell/crumbs';
import {roleLabel} from '~/components/people/roles';
import {NotInstalled, QueryView} from '~/components/states';
import {
  useCan,
  useDisableModule,
  useModule,
  useModuleLogs,
  useModulePlan,
  useModuleSettings,
  useTools,
  useUninstallModule,
  useUpdateModuleSettings,
  useUserRoles,
} from '~/data/queries';
import {ApiError, type JsonSchema, type Module} from '~/data/types';

function Section({
  icon,
  title,
  action,
  id,
  children,
}: {
  icon: React.ReactNode;
  title: string;
  action?: React.ReactNode;
  id?: string;
  children: React.ReactNode;
}) {
  return (
    <section id={id} className="scroll-mt-6 border-t pt-6 pb-10">
      <SectionLabel icon={icon} action={action}>
        {title}
      </SectionLabel>
      {children}
    </section>
  );
}

function ModelsSection({id}: {id: string}) {
  const plan = useModulePlan(id);
  if (plan.data?.slots.length === 0) return null;
  return (
    <Section icon={<BoxesIcon />} title="Models">
      <QueryView query={plan} skeleton={<Skeleton className="h-28" />}>
        {data => <ModelPlanView plan={data} />}
      </QueryView>
    </Section>
  );
}

/** What the manifest declares, as it says it, behind a "Raw" toggle. */
function RawAccess({module}: {module: Module}) {
  const [open, setOpen] = useState(false);
  const tier = module.sandbox && SANDBOX_TIERS[module.sandbox.tier];
  return (
    <div className="mt-5 space-y-3 border-t pt-4">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        {tier && (
          <p className="min-w-0 flex-1 text-caption text-muted-foreground">
            <span className="text-foreground">Sandbox: {tier[0]}.</span>{' '}
            {tier[1]}
          </p>
        )}
        <Button
          variant="ghost"
          size="sm"
          aria-expanded={open}
          onClick={() => setOpen(value => !value)}
          className="ml-auto"
        >
          <BracesIcon />
          Raw
        </Button>
      </div>
      {open && (
        <pre className="overflow-x-auto rounded-xl bg-muted/60 p-4 font-mono text-xs leading-5 motion-enter">
          {JSON.stringify(
            {permissions: module.permissions, sandbox: module.sandbox},
            null,
            2,
          )}
        </pre>
      )}
    </div>
  );
}

function PermissionsSection({module}: {module: Module}) {
  return (
    <Section icon={<ShieldCheckIcon />} title="Permissions">
      <AccessList module={module} />
      <Advanced>
        <RawAccess module={module} />
      </Advanced>
    </Section>
  );
}

/** The tools this module gives the assistant, as core lists them. */
function ToolsSection({id}: {id: string}) {
  const tools = useTools().data?.filter(tool => tool.name.startsWith(`${id}.`));
  if (!tools?.length) return null;
  return (
    <Section icon={<WrenchIcon />} title="Assistant tools">
      <ul className="divide-y">
        {tools.map(tool => (
          <li key={tool.name} className="flex items-center gap-4 py-3">
            <div className="min-w-0 flex-1">
              <p className="font-medium">{tool.title}</p>
              <p className="truncate text-muted-foreground">
                {tool.description}
              </p>
            </div>
            <Advanced>
              <code className="hidden font-mono text-xs text-muted-foreground sm:block">
                {tool.name}
              </code>
            </Advanced>
            <RiskMark risk={tool.risk} />
          </li>
        ))}
      </ul>
    </Section>
  );
}

function SettingsSection({id}: {id: string}) {
  const settings = useModuleSettings(id);
  const update = useUpdateModuleSettings(id);
  const advanced = useAdvanced();
  const schema = settings.data?.schema as JsonSchema | undefined;
  // The form comes from the module, which core asks at every start; one
  // that never answered, or shows nothing in this mode, has no section.
  const shown = Object.values(schema?.properties ?? {}).some(
    property => advanced || !property['x-bloom-advanced'],
  );
  if (
    !schema ||
    (!shown && changedAdvanced(schema, settings.data!.values).length === 0)
  ) {
    return null;
  }
  return (
    <Section icon={<SlidersHorizontalIcon />} title="Settings">
      <div className="max-w-xl">
        <SchemaForm
          schema={schema}
          values={settings.data!.values}
          pending={update.isPending}
          error={update.error}
          onSubmit={next =>
            update.mutate(next, {
              onSuccess: () => toast.success('Settings saved'),
            })
          }
        />
      </div>
    </Section>
  );
}

/** Which roles of people may use it. */
function AccessSection({id}: {id: string}) {
  const roles = useUserRoles().data;
  if (!roles) return null;
  const allowed = roles.filter(
    role =>
      role.permissions.includes('modules:use') &&
      (role.modules === '*' || role.modules.includes(id)),
  );
  return (
    <Section
      icon={<UsersIcon />}
      title="Who can use it"
      action={
        <Button asChild variant="ghost" size="sm">
          <Link to="/people?tab=roles" viewTransition>
            Edit
          </Link>
        </Button>
      }
    >
      {allowed.length === 0 ? (
        <p className="text-muted-foreground">No role can use it yet.</p>
      ) : (
        <ul className="flex flex-wrap gap-2">
          {allowed.map(role => (
            <li
              key={role.id}
              className="flex h-8 items-center gap-2 rounded-full border px-3"
            >
              {roleLabel(role)}
              <span className="text-muted-foreground tabular-nums">
                {role.users === 1 ? '1 person' : `${role.users} people`}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

// Core asks every module for its settings form and health; those requests
// fill a module's log without saying anything about it.
const REQUEST = /"(GET|POST|PUT|PATCH|DELETE) \/(_bloom|health)/;

/** Follows the newest line, unless the reader scrolled up to read. */
function useFollow(lines: string[] | undefined) {
  const box = useRef<HTMLPreElement>(null);
  const pinned = useRef(true);
  useEffect(() => {
    if (box.current && pinned.current) {
      box.current.scrollTop = box.current.scrollHeight;
    }
  }, [lines]);
  const onScroll = () => {
    const el = box.current!;
    pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
  };
  return {box, onScroll};
}

function Logs({id}: {id: string}) {
  const logs = useModuleLogs(id);
  const [requests, setRequests] = useState(false);
  const lines = logs.data?.lines.filter(
    line => requests || !REQUEST.test(line),
  );
  const {box, onScroll} = useFollow(lines);
  return (
    <QueryView query={logs} skeleton={<Skeleton className="h-64" />}>
      {() => (
        <div className="overflow-hidden rounded-xl border">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b bg-muted/50 px-4 py-2">
            <label className="flex items-center gap-2 text-caption text-muted-foreground">
              <Switch
                checked={requests}
                onCheckedChange={setRequests}
                aria-label="Show requests"
              />
              Show requests
            </label>
            <span className="ml-auto flex gap-1">
              <Button
                variant="ghost"
                size="sm"
                disabled={!lines?.length}
                onClick={() =>
                  void navigator.clipboard
                    .writeText(lines!.join('\n'))
                    .then(() => toast.success('Logs copied'))
                }
              >
                <CopyIcon />
                Copy
              </Button>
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
            </span>
          </div>
          {lines?.length ? (
            <pre
              ref={box}
              onScroll={onScroll}
              className="max-h-[28rem] overflow-auto p-4 font-mono text-xs leading-6"
            >
              {lines.join('\n')}
            </pre>
          ) : (
            <p className="p-4 text-muted-foreground">
              Nothing yet. Lines appear once it starts.
            </p>
          )}
        </div>
      )}
    </QueryView>
  );
}

function LogsSection({id, open}: {id: string; open: boolean}) {
  const [shown, setShown] = useState(open);
  useEffect(() => setShown(current => current || open), [open]);
  return (
    <Section
      id="logs"
      icon={<TerminalIcon />}
      title="Logs"
      action={
        <Button
          variant="ghost"
          size="sm"
          aria-expanded={shown}
          onClick={() => setShown(value => !value)}
        >
          {shown ? 'Hide' : 'Show'}
        </Button>
      }
    >
      {shown ? (
        <Logs id={id} />
      ) : (
        <p className="text-muted-foreground">The last 200 lines it printed.</p>
      )}
    </Section>
  );
}

function Fact({label, children}: {label: string; children: React.ReactNode}) {
  return (
    <div className="flex items-baseline justify-between gap-4 py-2.5 lg:block lg:space-y-0.5">
      <dt className="text-caption text-muted-foreground">{label}</dt>
      <dd className="min-w-0 truncate text-right lg:text-left">{children}</dd>
    </div>
  );
}

const PROBLEMS: Partial<Record<Module['status'], string>> = {
  failed: 'stopped working',
  crashed: 'stopped and is restarting',
  blocked: 'can’t run yet',
};

function MetaRail({module}: {module: Module}) {
  const github = module.source?.match(/github\.com[/:]([^/]+\/[^/@.]+)/)?.[1];
  const status = (
    <Fact label="Status">
      <ModuleStatus module={module} className="text-sm" />
      {['running', 'idle'].includes(module.status) && 'On'}
    </Fact>
  );
  return (
    <dl className="divide-y lg:divide-y-0">
      <Fact label="Made by">
        <ModuleAuthor module={module} className="text-sm text-foreground" />
      </Fact>
      {/* In Simple only when something is wrong; the switch says the rest. */}
      {PROBLEMS[module.status] ? status : <Advanced>{status}</Advanced>}
      <Advanced>
        <Fact label="Version">{module.version}</Fact>
        <Fact label="Id">
          <span className="inline-flex max-w-full items-center gap-1">
            <code className="truncate font-mono text-xs">{module.id}</code>
            <CopyButton value={module.id} what="Module id" label={null} />
          </span>
        </Fact>
        {module.source && (
          <Fact label="Source">
            {github ? (
              <a
                href={`https://github.com/${github}`}
                target="_blank"
                rel="noreferrer"
                className="inline-flex max-w-full items-center gap-2 underline-offset-4 hover:underline"
              >
                <BrandLogo name="github" size={20} />
                <span className="truncate">{github}</span>
              </a>
            ) : (
              <span className="font-mono text-xs break-all">
                {module.source}
              </span>
            )}
          </Fact>
        )}
      </Advanced>
    </dl>
  );
}

function Detail({module}: {module: Module}) {
  const manage = useCan('modules:manage');
  const seeRoles = useCan('users:manage');
  const disable = useDisableModule();
  const uninstall = useUninstallModule();
  const confirm = useConfirm();
  const navigate = useNavigate();
  const [enabling, setEnabling] = useState(false);
  const [logsOpen, setLogsOpen] = useState(false);
  // A failed module isn't on, whether its install or its process failed:
  // turning it on tries again.
  const enabled = isEnabled(module) && module.status !== 'failed';
  // Wanting more access has its own notice, with the way to allow it.
  const problem = module.access_changes.length
    ? undefined
    : PROBLEMS[module.status];
  const reason =
    module.manifest_errors.join(' ') || module.status_reason || undefined;
  // Why it is blocked is a next step; why it failed is its last error line,
  // which only Advanced shows.
  const advanced = useAdvanced();
  const shownReason =
    advanced || (module.status === 'blocked' && !module.manifest_errors.length)
      ? reason
      : undefined;

  async function remove() {
    const confirmed = await confirm({
      title: `Uninstall ${module.name}?`,
      message:
        'Its code is removed. Its data stays, so installing it again picks up where you left off.',
      confirmLabel: 'Uninstall',
      destructive: true,
    });
    if (!confirmed) return;
    await uninstall.mutateAsync(module.id);
    toast.success(`${module.name} was uninstalled`);
    await navigate('/modules', {viewTransition: true});
  }

  function showLogs() {
    setLogsOpen(true);
    requestAnimationFrame(() =>
      document.getElementById('logs')?.scrollIntoView({behavior: 'smooth'}),
    );
  }

  return (
    <>
      <ModuleArt
        module={module}
        className="h-40 w-full shrink-0 [mask-image:linear-gradient(#000_40%,transparent)] max-sm:h-28"
      />
      <div className="mx-auto w-full max-w-5xl px-(--space-page) pb-(--space-section)">
        <header className="-mt-10 mb-8 flex flex-wrap items-end gap-x-5 gap-y-5">
          <ModuleTile
            module={module}
            className="box-content size-14 rounded-xl border-4 border-background [&>svg]:size-6"
          />
          <div className="min-w-0 flex-1 basis-56 space-y-1">
            <h2 className="text-2xl leading-tight font-semibold tracking-tight">
              {module.name}
            </h2>
            <ModuleAuthor module={module} />
          </div>
          <div className="flex items-center gap-3">
            {manage && (
              <Switch
                aria-label={`Turn ${module.name} ${enabled ? 'off' : 'on'}`}
                checked={enabled}
                disabled={
                  module.status === 'installing' ||
                  module.manifest_errors.length > 0 ||
                  disable.isPending
                }
                onCheckedChange={checked =>
                  checked ? setEnabling(true) : disable.mutate(module.id)
                }
              />
            )}
            {isUsable(module) && module.has_ui && (
              <Button asChild>
                <Link to={`/m/${module.id}`} viewTransition>
                  Open
                  <ArrowUpRightIcon />
                </Link>
              </Button>
            )}
            {manage && (advanced || !module.builtin) && (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button variant="secondary" size="icon" aria-label="More">
                    <EllipsisIcon />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="w-48">
                  <Advanced>
                    <DropdownMenuItem onSelect={showLogs}>
                      <TerminalIcon />
                      View logs
                    </DropdownMenuItem>
                  </Advanced>
                  {!module.builtin && (
                    <DropdownMenuItem
                      variant="destructive"
                      disabled={enabled || uninstall.isPending}
                      onSelect={() => void remove()}
                    >
                      <Trash2Icon />
                      {enabled ? 'Turn off to uninstall' : 'Uninstall'}
                    </DropdownMenuItem>
                  )}
                </DropdownMenuContent>
              </DropdownMenu>
            )}
          </div>
        </header>

        {(problem || module.manifest_errors.length > 0) && (
          <div
            role="alert"
            className={cn(
              'mb-8 flex flex-wrap items-center gap-x-4 gap-y-3 rounded-xl px-4 py-3.5',
              module.status === 'failed' || module.manifest_errors.length
                ? 'bg-destructive/8'
                : 'bg-warning/10',
            )}
          >
            <CircleAlertIcon
              className={cn(
                'size-4 shrink-0',
                module.status === 'failed' || module.manifest_errors.length
                  ? 'text-destructive'
                  : 'text-warning',
              )}
            />
            <p className="min-w-0 flex-1 basis-60 break-words">
              <span className="font-medium">
                {problem
                  ? `${module.name} ${problem}`
                  : 'Its manifest has problems'}
              </span>
              {shownReason ? (
                <span className="text-muted-foreground">: {shownReason}</span>
              ) : (
                '.'
              )}
            </p>
            {manage && (
              <span className="flex gap-2">
                <Advanced>
                  <Button variant="secondary" size="sm" onClick={showLogs}>
                    View logs
                  </Button>
                </Advanced>
                {(module.status === 'failed' ||
                  module.status === 'blocked') && (
                  <Button size="sm" onClick={() => setEnabling(true)}>
                    <RotateCwIcon />
                    Try again
                  </Button>
                )}
              </span>
            )}
          </div>
        )}
        <AccessChanges module={module} className="mb-8" />
        {module.status === 'downloading' && (
          <div className="mb-8 rounded-xl bg-muted/60 px-4 py-3.5">
            <p className="mb-2 font-medium">Downloading its models</p>
            <ModuleDownloadProgress module={module} />
          </div>
        )}

        <div className="grid grid-cols-[minmax(0,1fr)] gap-x-12 lg:grid-cols-[minmax(0,1fr)_15rem]">
          <div className="min-w-0">
            <Section icon={<InfoIcon />} title="About">
              <p className="max-w-prose text-body leading-relaxed">
                {module.description}
              </p>
            </Section>
            {manage && <ModelsSection id={module.id} />}
            <PermissionsSection module={module} />
            <ToolsSection id={module.id} />
            {manage && isUsable(module) && <SettingsSection id={module.id} />}
            {seeRoles && <AccessSection id={module.id} />}
            {manage && (
              <Advanced>
                <LogsSection id={module.id} open={logsOpen} />
              </Advanced>
            )}
          </div>
          <aside
            aria-label="Details"
            className="max-lg:-order-1 max-lg:mb-6 lg:sticky lg:top-6 lg:self-start lg:border-t lg:pt-6"
          >
            <MetaRail module={module} />
          </aside>
        </div>
      </div>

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
  if (
    module.error instanceof ApiError &&
    module.error.problem.code === 'module_not_found'
  ) {
    return <NotInstalled />;
  }
  return (
    <QueryView
      query={module}
      skeleton={
        <div className="space-y-8">
          <Skeleton className="h-40 rounded-none" />
          <div className="page space-y-4 pt-0">
            <Skeleton className="h-8 w-56" />
            <Skeleton className="h-4 w-80 max-w-full" />
          </div>
        </div>
      }
    >
      {data => <Detail module={data} />}
    </QueryView>
  );
}
