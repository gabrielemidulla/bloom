import {
  CheckIcon,
  ChevronDownIcon,
  CpuIcon,
  DownloadIcon,
  GaugeIcon,
  HardDriveIcon,
  LibraryIcon,
  MemoryStickIcon,
  MoonIcon,
  PinIcon,
  SearchIcon,
  WaypointsIcon,
  XIcon,
} from 'lucide-react';
import {useState} from 'react';
import {useSearchParams} from 'react-router';
import {toast} from 'sonner';

import {
  Badge,
  BrandLogo,
  Button,
  cn,
  Input,
  Progress,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Skeleton,
  Spinner,
  Switch,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  Tooltip,
  useConfirm,
} from '@bloom/ui';
import {EmptyState, SectionLabel} from '@bloom/ui/page';
import {capability} from '~/components/capability';
import {deviceName} from '~/components/model-plan';
import {ModuleIcon} from '~/components/module-icon';
import {useCrumbs} from '~/components/shell/crumbs';
import {QueryView} from '~/components/states';
import {
  useBindRole,
  useCan,
  useCancelDownload,
  useCatalog,
  useDownloads,
  useHardware,
  useLoaded,
  useModelNames,
  useModules,
  usePinModel,
  useReclaimStorage,
  useRoles,
  useStartDownload,
  useStorage,
  useUnloadModel,
} from '~/data/queries';
import type {
  Catalog,
  CatalogModel,
  CatalogVariant,
  LoadedModel,
  Module,
  RoleBinding,
} from '~/data/types';
import {formatBytes, formatMemory, formatRelative} from '~/lib/format';

const AUTOMATIC = 'automatic';

function rows(count: number) {
  return (
    <div className="divide-y">
      {Array.from({length: count}, (_, row) => (
        <div key={row} className="flex items-center gap-4 py-4">
          <Skeleton className="size-9 rounded-md" />
          <div className="flex-1 space-y-2">
            <Skeleton className="h-4 w-40" />
            <Skeleton className="h-3.5 w-64 max-w-full" />
          </div>
        </div>
      ))}
    </div>
  );
}

const sizeOf = (variant: CatalogVariant) =>
  variant.source.files.reduce((sum, file) => sum + file.bytes, 0);

/** `qwen3.5-0.8b-q4_k_m` → `4-bit`: how finely a build keeps the weights. */
function bits(variant: string): string | undefined {
  const match = /[-_](?:q|iq)(\d)|[-_]f(16|32)\b|[-_]bf16\b/i.exec(variant);
  if (!match) return undefined;
  return `${match[1] ?? match[2] ?? 16}-bit`;
}

/**
 * Module names by role (`voice.transcriber` → Voice), so a list of roles
 * reads as who uses a model.
 */
function useUsers() {
  const modules = useModules().data ?? [];
  return (roles: string[]) =>
    [
      ...new Set(
        roles.map(role => {
          const [owner] = role.split('.');
          return (
            modules.find(module => module.id === owner)?.name ??
            (role.endsWith('.default') ? 'Default' : owner)
          );
        }),
      ),
    ].join(', ');
}

// --- Overview ---------------------------------------------------------------

function Meter({
  icon,
  title,
  detail,
  used,
  total,
}: {
  icon: React.ReactNode;
  title: string;
  detail: string;
  used: number;
  total: number;
}) {
  return (
    <div className="flex flex-1 flex-col gap-5 p-(--space-card)">
      <div className="flex min-w-0 items-center gap-3">
        {icon}
        <div className="min-w-0">
          <p className="truncate font-medium">{title}</p>
          <p className="text-[0.8125rem] text-muted-foreground">{detail}</p>
        </div>
      </div>
      <div className="space-y-2.5">
        <p>
          <span className="text-2xl font-semibold tracking-tight tabular-nums">
            {formatMemory(used)}
          </span>{' '}
          <span className="text-muted-foreground">
            of {formatMemory(total)}
          </span>
        </p>
        <Progress value={used / total} label={`${title} in use`} />
      </div>
    </div>
  );
}

const tile =
  'flex size-9 shrink-0 items-center justify-center rounded-md bg-muted [&_svg]:size-4';

function HardwareSection() {
  const hardware = useHardware();
  return (
    <QueryView
      query={hardware}
      skeleton={<Skeleton className="h-40 rounded-2xl" />}
    >
      {hw => (
        <div className="flex divide-border rounded-2xl border bg-card shadow-xs max-sm:flex-col max-sm:divide-y sm:divide-x">
          {hw.gpus.map(gpu => (
            <Meter
              key={gpu.index}
              icon={
                /nvidia/i.test(gpu.name) ? (
                  <BrandLogo name="nvidia" />
                ) : (
                  <span className={tile}>
                    <CpuIcon />
                  </span>
                )
              }
              title={gpu.name}
              detail="Graphics memory"
              used={gpu.total_mb - gpu.free_mb}
              total={gpu.total_mb}
            />
          ))}
          <Meter
            icon={
              <span className={tile}>
                <MemoryStickIcon />
              </span>
            }
            title={hw.cpu_name ?? hw.platform}
            detail={`Memory · ${hw.cpu_count} threads`}
            used={hw.ram_total_mb - hw.ram_available_mb}
            total={hw.ram_total_mb}
          />
        </div>
      )}
    </QueryView>
  );
}

function LoadedState({instance}: {instance: LoadedModel}) {
  if (instance.state !== 'ready') {
    return (
      <span className="flex items-center gap-1.5">
        <Spinner className="size-3.5" />
        {instance.state === 'loading' ? 'Loading' : 'Unloading'}
      </span>
    );
  }
  if (instance.busy > 0) return <span className="text-foreground">In use</span>;
  if (instance.unloads_in === null) return <span>Idle</span>;
  return (
    <span>
      Unloads{' '}
      {formatRelative(
        new Date(Date.now() + instance.unloads_in * 1000).toISOString(),
      )}
    </span>
  );
}

function LoadedRow({instance}: {instance: LoadedModel}) {
  const manage = useCan('models:manage');
  const name = useModelNames();
  const users = useUsers();
  const pin = usePinModel();
  const unload = useUnloadModel();
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-3 py-4">
      <span className={tile}>
        <WaypointsIcon />
      </span>
      <div className="min-w-0 flex-1 basis-56">
        <p className="flex items-center gap-2 font-medium">
          <span className="truncate">
            {name(instance.model) || instance.id}
          </span>
          <Badge variant="outline">{deviceName(instance.device)}</Badge>
        </p>
        <p className="flex flex-wrap gap-x-1.5 text-[0.8125rem] text-muted-foreground">
          <span>
            {formatMemory(instance.measured_mb ?? instance.estimate_mb)}
          </span>
          {instance.roles.length > 0 && (
            <span>· used by {users(instance.roles)}</span>
          )}
          <span>·</span>
          <LoadedState instance={instance} />
        </p>
      </div>
      {manage && (
        <div className="flex items-center gap-1.5">
          <Tooltip
            label={instance.pinned ? 'Pinned: stays loaded' : 'Keep it loaded'}
          >
            <Button
              variant={instance.pinned ? 'secondary' : 'ghost'}
              size="icon-sm"
              aria-label={instance.pinned ? 'Unpin' : 'Pin'}
              aria-pressed={instance.pinned}
              disabled={pin.isPending}
              onClick={() =>
                pin.mutate({id: instance.id, pinned: !instance.pinned})
              }
            >
              <PinIcon className={cn(instance.pinned && 'fill-current')} />
            </Button>
          </Tooltip>
          <Button
            variant="secondary"
            size="sm"
            disabled={unload.isPending || instance.state !== 'ready'}
            onClick={() => unload.mutate(instance.id)}
          >
            Unload
          </Button>
        </div>
      )}
    </li>
  );
}

function LoadedSection() {
  const loaded = useLoaded();
  return (
    <section>
      <SectionLabel icon={<WaypointsIcon />}>Loaded now</SectionLabel>
      <QueryView query={loaded} skeleton={rows(2)}>
        {instances =>
          instances.length === 0 ? (
            <EmptyState
              icon={<MoonIcon />}
              title="Nothing loaded"
              description="Models load on first use."
            />
          ) : (
            <ul className="divide-y border-y">
              {instances.map(instance => (
                <LoadedRow key={instance.id} instance={instance} />
              ))}
            </ul>
          )
        }
      </QueryView>
    </section>
  );
}

// --- Library ----------------------------------------------------------------

const FITS: Record<
  CatalogVariant['fit']['kind'],
  {label: string; variant: 'outline' | 'secondary' | 'warning'}
> = {
  gpu: {label: 'Fits the GPU', variant: 'outline'},
  cpu: {label: 'Runs on CPU', variant: 'secondary'},
  none: {label: 'Too large', variant: 'warning'},
};

/** The build to offer first: one already here, else the best that fits. */
function best(model: CatalogModel): CatalogVariant {
  const rank = (variant: CatalogVariant) =>
    (variant.downloaded ? 4 : 0) +
    {gpu: 2, cpu: 1, none: 0}[variant.fit.kind] +
    variant.quality / 100;
  return [...model.variants].sort((a, b) => rank(b) - rank(a))[0];
}

function DownloadButton({variant}: {variant: CatalogVariant}) {
  const manage = useCan('models:manage');
  // Newest first: the one that says what is happening now.
  const latest = useDownloads().data?.find(item => item.variant === variant.id);
  const running = latest?.status === 'running' ? latest : undefined;
  const failed = latest?.status === 'failed' && !variant.downloaded;
  const start = useStartDownload();
  const cancel = useCancelDownload();
  if (variant.downloaded) {
    return (
      <span className="flex h-8 items-center gap-1.5 px-1 text-[0.8125rem] text-muted-foreground">
        <CheckIcon className="size-4" />
        Downloaded
      </span>
    );
  }
  if (running) {
    return (
      <div className="flex w-full items-center gap-3 sm:w-64">
        <Progress
          className="flex-1"
          value={running.bytes_done / Math.max(running.bytes_total, 1)}
          label={`Downloading ${variant.id}`}
        />
        <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
          {formatBytes(running.bytes_done)} of{' '}
          {formatBytes(running.bytes_total)}
        </span>
        {manage && (
          <Tooltip label="Cancel">
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label="Cancel download"
              disabled={cancel.isPending}
              onClick={() => cancel.mutate(running.id)}
            >
              <XIcon />
            </Button>
          </Tooltip>
        )}
      </div>
    );
  }
  if (!manage || variant.fit.kind === 'none') return null;
  return (
    <Button
      variant="secondary"
      size="sm"
      disabled={start.isPending}
      onClick={() => start.mutate(variant.id)}
    >
      <DownloadIcon />
      {failed ? 'Retry' : 'Download'} · {formatBytes(sizeOf(variant))}
    </Button>
  );
}

function ModelRow({model}: {model: CatalogModel}) {
  const [open, setOpen] = useState(false);
  const pick = best(model);
  const others = model.variants.filter(variant => variant !== pick);
  const fit = FITS[pick.fit.kind];
  const {icon: Icon, label} = capability(model.capability);
  const failed = useDownloads().data?.find(
    item => item.variant === pick.id && item.status === 'failed',
  );
  return (
    <li className="py-4">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
        <Tooltip label={label}>
          <span tabIndex={0} className={tile}>
            <Icon />
          </span>
        </Tooltip>
        <div className="min-w-0 flex-1 basis-56">
          <p className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{model.name}</span>
            <Tooltip label={pick.fit.reason}>
              <Badge variant={fit.variant} tabIndex={0}>
                {fit.label}
              </Badge>
            </Tooltip>
          </p>
          <p className="truncate text-muted-foreground">{model.description}</p>
          {failed && !pick.downloaded && (
            <p className="text-[0.8125rem] break-words text-destructive">
              {failed.error ?? 'The download failed.'}
            </p>
          )}
        </div>
        <div className="flex items-center gap-1">
          <DownloadButton variant={pick} />
          <Tooltip label={open ? 'Fewer details' : 'Other builds and licence'}>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-expanded={open}
              aria-label="More about this model"
              onClick={() => setOpen(value => !value)}
            >
              <ChevronDownIcon
                className={cn('transition-transform', open && 'rotate-180')}
              />
            </Button>
          </Tooltip>
        </div>
      </div>
      {open && (
        <div className="mt-3 ml-13 space-y-3 motion-enter max-sm:ml-0">
          <p className="flex flex-wrap items-center gap-x-4 gap-y-2 text-[0.8125rem] text-muted-foreground">
            <span>
              {model.license.spdx}
              {model.license.commercial
                ? ' · commercial use allowed'
                : ' · not for commercial use'}
              {model.license.gated && ' · accept its licence on Hugging Face'}
            </span>
            <a
              href={`https://huggingface.co/${pick.source.hf_repo}`}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 text-foreground underline-offset-4 hover:underline"
            >
              <BrandLogo name="huggingface" size={20} />
              Hugging Face
            </a>
          </p>
          {others.length > 0 && (
            <ul className="divide-y rounded-xl border">
              {others.map(variant => (
                <li
                  key={variant.id}
                  className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-2.5"
                >
                  <Tooltip label={variant.id}>
                    <span tabIndex={0} className="min-w-0 flex-1 basis-40">
                      {sizeOf(variant) < sizeOf(pick) ? 'Smaller' : 'Sharper'}
                      {bits(variant.id) && (
                        <span className="text-muted-foreground">
                          {' '}
                          · {bits(variant.id)}
                        </span>
                      )}
                      <span className="text-muted-foreground">
                        {' '}
                        · {FITS[variant.fit.kind].label}
                      </span>
                    </span>
                  </Tooltip>
                  <DownloadButton variant={variant} />
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </li>
  );
}

function LibraryTab() {
  const catalog = useCatalog();
  const [params] = useSearchParams();
  const [query, setQuery] = useState(params.get('q') ?? '');
  const [kind, setKind] = useState<string>();
  const [fits, setFits] = useState(true);
  return (
    <QueryView query={catalog} skeleton={rows(5)}>
      {({models}) => {
        const words = query.trim().toLowerCase();
        const kinds = [...new Set(models.map(model => model.capability))];
        const shown = models.filter(
          model =>
            (!kind || model.capability === kind) &&
            (!fits || model.variants.some(v => v.fit.kind !== 'none')) &&
            `${model.name} ${model.description}`.toLowerCase().includes(words),
        );
        return (
          <>
            <div className="mb-4 flex flex-wrap items-center gap-2">
              <div className="relative w-full sm:w-60">
                <SearchIcon className="pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2 text-muted-foreground" />
                <Input
                  type="search"
                  aria-label="Search models"
                  placeholder="Search"
                  value={query}
                  onChange={event => setQuery(event.target.value)}
                  className="rounded-full pl-10"
                />
              </div>
              <div
                role="group"
                aria-label="Filter by kind"
                className="flex flex-wrap gap-1.5"
              >
                {[undefined, ...kinds].map(name => (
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
              <label className="flex items-center gap-2 text-[0.8125rem] text-muted-foreground sm:ml-auto">
                <Switch checked={fits} onCheckedChange={setFits} />
                Fits this machine
              </label>
            </div>
            {shown.length === 0 ? (
              <EmptyState
                icon={<LibraryIcon />}
                title="No models match"
                description={
                  models.length === 0
                    ? 'The catalog is empty.'
                    : 'Try another word, or show every model.'
                }
              />
            ) : (
              <ul className="divide-y">
                {shown.map(model => (
                  <ModelRow key={model.id} model={model} />
                ))}
              </ul>
            )}
          </>
        );
      }}
    </QueryView>
  );
}

// --- Assignments ------------------------------------------------------------

function AssignmentRow({
  binding: role,
  catalog,
  module,
}: {
  binding: RoleBinding;
  catalog: Catalog | undefined;
  module: Module | undefined;
}) {
  const manage = useCan('models:manage');
  const bind = useBindRole();
  const confirm = useConfirm();
  const name = useModelNames();
  const {plan} = role;
  const {label, icon: Icon} = capability(role.capability);
  const chosen = role.binding?.origin === 'admin' ? role.binding.variant : null;
  const options = (catalog?.models ?? [])
    .filter(model => model.capability === role.capability)
    .flatMap(model =>
      model.variants
        .filter(variant => variant.id === chosen || variant.downloaded)
        .map(variant => ({
          id: variant.id,
          label: [model.name, bits(variant.id)].filter(Boolean).join(' · '),
        })),
    );
  const slot = role.role.split('.').slice(1).join(' ');

  async function change(value: string) {
    const variant = value === AUTOMATIC ? null : value;
    // Vectors from one embedding model mean nothing to another.
    const reindex = role.capability === 'embed' && role.binding !== null;
    if (
      reindex &&
      !(await confirm({
        title: 'Change the embedding model?',
        message:
          'Modules using it must rebuild what they indexed before search works again.',
        confirmLabel: 'Change model',
        destructive: true,
      }))
    ) {
      return;
    }
    bind.mutate({role: role.role, variant, acknowledgeReindex: reindex});
  }

  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-3 py-3.5">
      <Tooltip label={role.role}>
        <span tabIndex={0} className={tile}>
          {module ? <ModuleIcon name={module.icon} /> : <Icon />}
        </span>
      </Tooltip>
      <div className="min-w-0 flex-1 basis-48">
        <p className="font-medium">
          {module ? `${module.name}` : label}
          {module && (
            <span className="font-normal text-muted-foreground">
              {' '}
              · {slot.charAt(0).toUpperCase() + slot.slice(1)}
            </span>
          )}
        </p>
        {plan.status === 'unsatisfied' ? (
          <p className="text-[0.8125rem] text-destructive">{plan.reason}</p>
        ) : (
          module && (
            <p className="text-[0.8125rem] text-muted-foreground">{label}</p>
          )
        )}
      </div>
      <Select
        value={chosen ?? AUTOMATIC}
        disabled={!manage || bind.isPending}
        onValueChange={change}
      >
        <SelectTrigger
          className="w-full min-w-0 rounded-full sm:w-72"
          aria-label={`Model for ${module?.name ?? label}`}
        >
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={AUTOMATIC}>
            {plan.model && !chosen
              ? `Automatic · ${name(plan.model)}`
              : 'Automatic'}
          </SelectItem>
          {options.map(option => (
            <SelectItem key={option.id} value={option.id}>
              {option.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </li>
  );
}

function AssignmentsTab() {
  const roles = useRoles();
  const catalog = useCatalog();
  const modules = useModules().data ?? [];
  return (
    <QueryView query={roles} skeleton={rows(4)}>
      {list => {
        const defaults = list.filter(role => role.system);
        const byModule = list.filter(role => !role.system);
        const ownerOf = (role: RoleBinding) =>
          modules.find(module => module.id === role.role.split('.')[0]);
        return list.length === 0 ? (
          <EmptyState
            icon={<WaypointsIcon />}
            title="Nothing to assign yet"
            description="Download a model, or turn on a module that needs one."
          />
        ) : (
          <div className="space-y-8">
            <p className="text-muted-foreground">
              Modules that pick the same model share it, so it loads once.
            </p>
            {(
              [
                ['Defaults', defaults],
                ['By module', byModule],
              ] as const
            ).map(
              ([title, group]) =>
                group.length > 0 && (
                  <section key={title}>
                    <SectionLabel>{title}</SectionLabel>
                    <ul className="divide-y border-y">
                      {group.map(role => (
                        <AssignmentRow
                          key={role.role}
                          binding={role}
                          catalog={catalog.data}
                          module={role.system ? undefined : ownerOf(role)}
                        />
                      ))}
                    </ul>
                  </section>
                ),
            )}
          </div>
        );
      }}
    </QueryView>
  );
}

// --- Storage ----------------------------------------------------------------

function StorageTab() {
  const manage = useCan('models:manage');
  const name = useModelNames();
  const users = useUsers();
  const modules = useModules().data ?? [];
  const storage = useStorage();
  const reclaim = useReclaimStorage();
  const start = useStartDownload();
  const confirm = useConfirm();

  async function free(bytes: number) {
    const confirmed = await confirm({
      title: `Free ${formatBytes(bytes)}?`,
      message:
        'Deletes downloaded models nothing is assigned to. You can download them again any time.',
      confirmLabel: 'Delete unused models',
      destructive: true,
    });
    if (!confirmed) return;
    reclaim.mutate(undefined, {
      onSuccess: () => toast.success(`Freed ${formatBytes(bytes)}`),
    });
  }

  return (
    <QueryView query={storage} skeleton={rows(3)}>
      {data => (
        <div className="space-y-8">
          <div className="flex flex-wrap items-center justify-between gap-6 rounded-2xl border bg-card p-(--space-card) shadow-xs">
            <dl className="flex flex-wrap gap-x-12 gap-y-5">
              {[
                ['Models', data.used_bytes],
                ['Free on disk', data.disk_free_bytes],
                ['Unused', data.reclaimable_bytes],
              ].map(([label, bytes]) => (
                <div key={label} className="space-y-1">
                  <dt className="text-[0.8125rem] text-muted-foreground">
                    {label}
                  </dt>
                  <dd className="text-2xl font-semibold tracking-tight tabular-nums">
                    {formatBytes(Number(bytes))}
                  </dd>
                </div>
              ))}
            </dl>
            {manage && data.reclaimable_bytes > 0 && (
              <Button
                variant="secondary"
                disabled={reclaim.isPending}
                onClick={() => free(data.reclaimable_bytes)}
              >
                Free {formatBytes(data.reclaimable_bytes)}
              </Button>
            )}
          </div>
          <section>
            <SectionLabel icon={<HardDriveIcon />}>Downloaded</SectionLabel>
            {data.variants.length === 0 ? (
              <EmptyState
                icon={<HardDriveIcon />}
                title="No models downloaded"
                description="Pick one in the library, or turn on a module."
              />
            ) : (
              <ul className="divide-y border-y">
                {data.variants.map(item => {
                  const owners = [
                    ...new Set(item.roles.map(role => role.split('.')[0])),
                  ];
                  return (
                    <li
                      key={item.variant}
                      className="flex flex-wrap items-center gap-x-4 gap-y-2 py-3.5"
                    >
                      <div className="min-w-0 flex-1 basis-48">
                        <Tooltip label={item.variant}>
                          <p tabIndex={0} className="truncate font-medium">
                            {name(item.model)}
                            {bits(item.variant) && (
                              <span className="font-normal text-muted-foreground">
                                {' '}
                                · {bits(item.variant)}
                              </span>
                            )}
                          </p>
                        </Tooltip>
                      </div>
                      {!item.complete ? (
                        <span className="flex items-center gap-2">
                          <Badge variant="warning">Partial</Badge>
                          {manage && (
                            <Button
                              variant="secondary"
                              size="sm"
                              disabled={start.isPending}
                              onClick={() => start.mutate(item.variant)}
                            >
                              Resume
                            </Button>
                          )}
                        </span>
                      ) : owners.length > 0 ? (
                        <Tooltip label={`Used by ${users(item.roles)}`}>
                          <span tabIndex={0} className="flex -space-x-1.5">
                            {owners.map(owner => {
                              const module = modules.find(m => m.id === owner);
                              return (
                                <span
                                  key={owner}
                                  className="flex size-7 items-center justify-center rounded-full border-2 border-background bg-muted [&_svg]:size-3.5"
                                >
                                  {module ? (
                                    <ModuleIcon name={module.icon} />
                                  ) : (
                                    <GaugeIcon />
                                  )}
                                </span>
                              );
                            })}
                          </span>
                        </Tooltip>
                      ) : (
                        <Badge variant="outline">Unused</Badge>
                      )}
                      <span className="w-20 text-right tabular-nums">
                        {formatBytes(item.bytes)}
                      </span>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        </div>
      )}
    </QueryView>
  );
}

const TABS = ['overview', 'library', 'assignments', 'storage'];

export default function Models() {
  useCrumbs({label: 'Models'});
  const [params, setParams] = useSearchParams();
  // `roles` was this tab's name before; old links still land on it.
  const asked =
    params.get('tab') === 'roles' ? 'assignments' : params.get('tab');
  const tab = TABS.includes(asked ?? '') ? asked! : 'overview';
  return (
    <Tabs
      value={tab}
      onValueChange={next =>
        setParams(next === 'overview' ? {} : {tab: next}, {replace: true})
      }
    >
      <div className="sticky top-0 z-10 mx-auto w-full max-w-5xl bg-background px-(--space-page) pt-4">
        <TabsList>
          <TabsTrigger value="overview">
            <GaugeIcon />
            Overview
          </TabsTrigger>
          <TabsTrigger value="library">
            <LibraryIcon />
            Library
          </TabsTrigger>
          <TabsTrigger value="assignments">
            <WaypointsIcon />
            Assignments
          </TabsTrigger>
          <TabsTrigger value="storage">
            <HardDriveIcon />
            Storage
          </TabsTrigger>
        </TabsList>
      </div>
      <div className="page pt-6">
        <TabsContent value="overview" className="space-y-10">
          <HardwareSection />
          <LoadedSection />
        </TabsContent>
        <TabsContent value="library">
          <LibraryTab />
        </TabsContent>
        <TabsContent value="assignments">
          <AssignmentsTab />
        </TabsContent>
        <TabsContent value="storage">
          <StorageTab />
        </TabsContent>
      </div>
    </Tabs>
  );
}
