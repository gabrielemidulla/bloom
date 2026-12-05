import {CheckIcon, DownloadIcon, PinIcon, XIcon} from 'lucide-react';
import {useSearchParams} from 'react-router';
import {toast} from 'sonner';

import {capability} from '~/components/capability';
import {useConfirm} from '~/components/confirm';
import {Spinner} from '~/components/form';
import {useCrumbs} from '~/components/shell/crumbs';
import {
  EmptyState,
  PageHeader,
  QueryView,
  SectionTitle,
} from '~/components/states';
import {Badge} from '~/components/ui/badge';
import {Button} from '~/components/ui/button';
import {Card, CardDescription, CardTitle} from '~/components/ui/card';
import {Progress} from '~/components/ui/progress';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '~/components/ui/select';
import {Skeleton} from '~/components/ui/skeleton';
import {Tabs, TabsContent, TabsList, TabsTrigger} from '~/components/ui/tabs';
import {Tooltip} from '~/components/ui/tooltip';
import {
  useBindRole,
  useCancelDownload,
  useCatalog,
  useDownloads,
  useHardware,
  useIsAdmin,
  useLoaded,
  useModelNames,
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
  RoleBinding,
} from '~/data/types';
import {formatBytes, formatMemory, formatRelative} from '~/lib/format';
import {cn} from '~/lib/utils';

const AUTOMATIC = 'automatic';

function rows(count: number, className: string) {
  return (
    <div className="space-y-4">
      {Array.from({length: count}, (_, row) => (
        <Skeleton key={row} className={cn('rounded-xl', className)} />
      ))}
    </div>
  );
}

/** `qwen3.5-0.8b-q4_k_m` of `qwen3.5-0.8b` → `q4_k_m`. */
const shortVariant = (model: string | null, variant: string) =>
  model && variant.startsWith(`${model}-`)
    ? variant.slice(model.length + 1)
    : variant;

const sizeOf = (variant: CatalogVariant) =>
  variant.source.files.reduce((sum, file) => sum + file.bytes, 0);

// --- Overview ---------------------------------------------------------------

function Meter({
  title,
  detail,
  used,
  total,
}: {
  title: string;
  detail: string;
  used: number;
  total: number;
}) {
  return (
    <Card className="flex flex-col gap-5">
      <div className="min-w-0 space-y-1">
        <CardDescription>{detail}</CardDescription>
        <CardTitle className="truncate">{title}</CardTitle>
      </div>
      <div className="space-y-2.5">
        <p>
          <span className="text-2xl font-semibold tracking-tight">
            {formatMemory(used)}
          </span>{' '}
          <span className="text-muted-foreground">
            of {formatMemory(total)} in use
          </span>
        </p>
        <Progress value={used / total} label={`${title} in use`} />
      </div>
    </Card>
  );
}

function HardwareSection() {
  const hardware = useHardware();
  return (
    <section>
      <SectionTitle
        title="Hardware"
        description="What Bloom can use on this machine."
      />
      <QueryView
        query={hardware}
        skeleton={
          <div className="grid gap-4 sm:grid-cols-2">
            <Skeleton className="h-40 rounded-xl" />
            <Skeleton className="h-40 rounded-xl" />
          </div>
        }
      >
        {hw => (
          <div className="grid gap-4 sm:grid-cols-2">
            {hw.gpus.map(gpu => (
              <Meter
                key={gpu.index}
                title={gpu.name}
                detail="GPU memory"
                used={gpu.total_mb - gpu.free_mb}
                total={gpu.total_mb}
              />
            ))}
            <Meter
              title={`${hw.cpu_name ?? hw.platform} · ${hw.cpu_count} threads`}
              detail="System memory"
              used={hw.ram_total_mb - hw.ram_available_mb}
              total={hw.ram_total_mb}
            />
          </div>
        )}
      </QueryView>
    </section>
  );
}

function LoadedState({instance}: {instance: LoadedModel}) {
  if (instance.state !== 'ready') {
    return (
      <Badge variant="secondary">
        <Spinner className="size-3" />
        {instance.state === 'loading' ? 'Loading' : 'Unloading'}
      </Badge>
    );
  }
  if (instance.busy > 0) {
    return (
      <Badge variant="success">
        <span className="size-1.5 rounded-full bg-current" />
        In use
      </Badge>
    );
  }
  return (
    <Badge variant="outline">
      {instance.unloads_in === null
        ? 'Idle'
        : `Unloads ${formatRelative(
            new Date(Date.now() + instance.unloads_in * 1000).toISOString(),
          )}`}
    </Badge>
  );
}

function LoadedRow({instance}: {instance: LoadedModel}) {
  const admin = useIsAdmin();
  const name = useModelNames();
  const pin = usePinModel();
  const unload = useUnloadModel();
  return (
    <li className="flex flex-wrap items-center gap-x-6 gap-y-3 p-(--space-card)">
      <div className="min-w-0 flex-1 basis-64 space-y-1.5">
        <div className="flex flex-wrap items-center gap-2.5">
          <p className="font-medium">{name(instance.model) || instance.id}</p>
          <LoadedState instance={instance} />
        </div>
        <p className="text-muted-foreground">
          {formatMemory(instance.measured_mb ?? instance.estimate_mb)} on{' '}
          {instance.device}
          {instance.roles.length > 0 && (
            <>
              {' · '}
              <span className="font-mono text-[0.8125rem] break-words">
                {instance.roles.join(', ')}
              </span>
            </>
          )}
        </p>
      </div>
      {admin && (
        <div className="flex items-center gap-2">
          <Tooltip
            label={
              instance.pinned
                ? 'Pinned: stays loaded. Click to unpin.'
                : 'Pin to keep it loaded'
            }
          >
            <Button
              variant={instance.pinned ? 'secondary' : 'ghost'}
              size="icon"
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
      <SectionTitle
        title="Loaded now"
        description="Models in memory. They load on demand and unload when idle."
      />
      <QueryView query={loaded} skeleton={rows(2, 'h-24')}>
        {instances =>
          instances.length === 0 ? (
            <EmptyState
              title="Nothing is loaded"
              description="A model loads the first time a module needs it, and leaves memory a few minutes after its last use."
            />
          ) : (
            <Card className="p-0">
              <ul className="divide-y">
                {instances.map(instance => (
                  <LoadedRow key={instance.id} instance={instance} />
                ))}
              </ul>
            </Card>
          )
        }
      </QueryView>
    </section>
  );
}

// --- Library ----------------------------------------------------------------

const FITS: Record<
  CatalogVariant['fit']['kind'],
  {label: string; variant: 'success' | 'secondary' | 'destructive'}
> = {
  gpu: {label: 'Fits the GPU', variant: 'success'},
  cpu: {label: 'Runs on CPU', variant: 'secondary'},
  none: {label: 'Too large', variant: 'destructive'},
};

function VariantRow({
  model,
  variant,
  downloaded,
}: {
  model: string;
  variant: CatalogVariant;
  downloaded: boolean;
}) {
  const admin = useIsAdmin();
  // Newest first: the one that says what is happening now.
  const latest = useDownloads().data?.find(item => item.variant === variant.id);
  const running = latest?.status === 'running' ? latest : undefined;
  const failed = latest?.status === 'failed' && !downloaded ? latest : null;
  const start = useStartDownload();
  const cancel = useCancelDownload();
  const fit = FITS[variant.fit.kind];
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-2.5 py-3.5 first:pt-0 last:pb-0">
      <div className="min-w-0 flex-1 basis-44 space-y-1">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="font-mono text-[0.8125rem] font-medium break-all">
            {shortVariant(model, variant.id)}
          </span>
          <Tooltip label={variant.fit.reason}>
            <Badge variant={fit.variant} tabIndex={0}>
              {fit.label}
            </Badge>
          </Tooltip>
        </div>
        <p className="text-[0.8125rem] text-muted-foreground">
          {formatBytes(sizeOf(variant))} on disk
          {variant.fit.memory_mb !== null &&
            ` · ${formatMemory(variant.fit.memory_mb)} in memory`}
        </p>
        {failed && (
          <p className="text-[0.8125rem] break-words text-destructive">
            {failed.error ?? 'The download failed.'}
          </p>
        )}
      </div>
      {running ? (
        admin && (
          <Button
            variant="secondary"
            size="sm"
            disabled={cancel.isPending}
            onClick={() => cancel.mutate(running.id)}
          >
            <XIcon />
            Cancel
          </Button>
        )
      ) : downloaded ? (
        <span className="flex h-8 items-center gap-1.5 text-muted-foreground">
          <CheckIcon className="size-4" />
          Downloaded
        </span>
      ) : (
        admin &&
        variant.fit.kind !== 'none' && (
          <Button
            variant="secondary"
            size="sm"
            disabled={start.isPending}
            onClick={() => start.mutate(variant.id)}
          >
            <DownloadIcon />
            {failed ? 'Retry' : 'Download'}
          </Button>
        )
      )}
      {running && (
        <div className="flex basis-full items-center gap-3 motion-enter">
          <Progress
            className="flex-1"
            value={running.bytes_done / running.bytes_total}
            label={`Downloading ${variant.id}`}
          />
          <p className="shrink-0 text-right text-xs text-muted-foreground tabular-nums">
            {formatBytes(running.bytes_done)} of{' '}
            {formatBytes(running.bytes_total)}
          </p>
        </div>
      )}
    </li>
  );
}

function ModelCard({
  model,
  downloaded,
}: {
  model: CatalogModel;
  downloaded: string[];
}) {
  return (
    <Card className="flex flex-col gap-5">
      <div className="space-y-1.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>{model.name}</CardTitle>
          <Tooltip
            label={
              model.license.gated
                ? 'Gated: accept its license on Hugging Face first.'
                : model.license.commercial
                  ? 'Commercial use allowed.'
                  : 'Not for commercial use.'
            }
          >
            <Badge variant="outline" tabIndex={0}>
              {model.license.spdx}
            </Badge>
          </Tooltip>
        </div>
        <CardDescription>{model.description}</CardDescription>
      </div>
      <ul className="mt-auto divide-y border-t pt-3.5">
        {model.variants.map(variant => (
          <VariantRow
            key={variant.id}
            model={model.id}
            variant={variant}
            downloaded={variant.downloaded ?? downloaded.includes(variant.id)}
          />
        ))}
      </ul>
    </Card>
  );
}

function LibraryTab() {
  const catalog = useCatalog();
  return (
    <QueryView query={catalog} skeleton={rows(3, 'h-40')}>
      {({models, downloaded}) =>
        models.length === 0 ? (
          <EmptyState
            title="The catalog is empty"
            description="Bloom ships with a curated catalog in catalog/*.yaml. Add entries there and they appear here."
          />
        ) : (
          <div className="space-y-(--space-section)">
            {[...new Set(models.map(model => model.capability))].map(group => (
              <section key={group}>
                <SectionTitle title={capability(group).label} />
                <div className="grid gap-4 lg:grid-cols-2">
                  {models
                    .filter(model => model.capability === group)
                    .map(model => (
                      <ModelCard
                        key={model.id}
                        model={model}
                        downloaded={downloaded}
                      />
                    ))}
                </div>
              </section>
            ))}
          </div>
        )
      }
    </QueryView>
  );
}

// --- Roles ------------------------------------------------------------------

function RoleRow({
  binding: role,
  catalog,
}: {
  binding: RoleBinding;
  catalog: Catalog | undefined;
}) {
  const admin = useIsAdmin();
  const bind = useBindRole();
  const confirm = useConfirm();
  const name = useModelNames();
  const {plan} = role;
  const chosen = role.binding?.origin === 'admin' ? role.binding.variant : null;
  const options = (catalog?.models ?? [])
    .filter(model => model.capability === role.capability)
    .flatMap(model =>
      model.variants
        .filter(
          variant =>
            variant.id === chosen ||
            (variant.downloaded ?? catalog?.downloaded.includes(variant.id)),
        )
        .map(variant => ({
          id: variant.id,
          label: `${model.name} · ${shortVariant(model.id, variant.id)}`,
        })),
    );

  async function change(value: string) {
    const variant = value === AUTOMATIC ? null : value;
    // Vectors from one embedding model mean nothing to another.
    const reindex = role.capability === 'embed' && role.binding !== null;
    if (
      reindex &&
      !(await confirm({
        title: 'Change the embedding model?',
        message:
          'Modules using this role must rebuild what they indexed with the old model before search works again.',
        confirmLabel: 'Change model',
        destructive: true,
      }))
    ) {
      return;
    }
    bind.mutate({role: role.role, variant, acknowledgeReindex: reindex});
  }

  return (
    <li className="flex flex-wrap items-center gap-x-6 gap-y-3 p-(--space-card)">
      <div className="min-w-0 flex-1 basis-56 space-y-1">
        <p className="font-mono text-[0.8125rem] font-medium break-all">
          {role.role}
        </p>
        <p className="text-muted-foreground">
          {capability(role.capability).label} ·{' '}
          {role.system ? 'System default' : 'Module slot'}
        </p>
        {plan.status === 'unsatisfied' && (
          <p className="text-[0.8125rem] break-words text-destructive">
            {plan.reason}
          </p>
        )}
      </div>
      <Select
        value={chosen ?? AUTOMATIC}
        disabled={!admin || bind.isPending}
        onValueChange={change}
      >
        <SelectTrigger
          className="w-full min-w-0 sm:w-80"
          aria-label={`Model for ${role.role}`}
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

function RolesTab() {
  const roles = useRoles();
  const catalog = useCatalog();
  return (
    <section>
      <SectionTitle
        title="Roles"
        description="Modules ask for a role, never a model. Roles bound to the same model share one loaded copy. Only downloaded models can be picked."
      />
      <QueryView query={roles} skeleton={rows(4, 'h-20')}>
        {list =>
          list.length === 0 ? (
            <EmptyState
              title="No roles yet"
              description="Roles appear when you download a first model or enable a module that needs one."
            />
          ) : (
            <Card className="p-0">
              <ul className="divide-y">
                {list.map(role => (
                  <RoleRow
                    key={role.role}
                    binding={role}
                    catalog={catalog.data}
                  />
                ))}
              </ul>
            </Card>
          )
        }
      </QueryView>
    </section>
  );
}

// --- Storage ----------------------------------------------------------------

function StorageTab() {
  const admin = useIsAdmin();
  const name = useModelNames();
  const storage = useStorage();
  const reclaim = useReclaimStorage();
  const confirm = useConfirm();

  async function free(bytes: number) {
    const confirmed = await confirm({
      title: `Free ${formatBytes(bytes)}?`,
      message:
        'Deletes downloaded models that no role uses. You can download them again at any time.',
      confirmLabel: 'Delete unused models',
      destructive: true,
    });
    if (!confirmed) return;
    reclaim.mutate(undefined, {
      onSuccess: () => toast.success(`Freed ${formatBytes(bytes)}`),
    });
  }

  return (
    <QueryView query={storage} skeleton={rows(2, 'h-36')}>
      {data => (
        <div className="space-y-(--space-section)">
          <Card className="flex flex-wrap items-center justify-between gap-6">
            <dl className="flex flex-wrap gap-x-12 gap-y-5">
              {[
                ['Models on disk', data.used_bytes],
                ['Free on disk', data.disk_free_bytes],
                ['Not used by any role', data.reclaimable_bytes],
              ].map(([label, bytes]) => (
                <div key={label} className="space-y-1">
                  <dt className="text-muted-foreground">{label}</dt>
                  <dd className="text-2xl font-semibold tracking-tight">
                    {formatBytes(Number(bytes))}
                  </dd>
                </div>
              ))}
            </dl>
            {admin && (
              <Button
                variant="secondary"
                disabled={data.reclaimable_bytes === 0 || reclaim.isPending}
                onClick={() => free(data.reclaimable_bytes)}
              >
                {data.reclaimable_bytes > 0
                  ? `Free ${formatBytes(data.reclaimable_bytes)}`
                  : 'Nothing to free'}
              </Button>
            )}
          </Card>
          <section>
            <SectionTitle title="Downloaded models" />
            {data.variants.length === 0 ? (
              <EmptyState
                title="No models downloaded"
                description="Pick one from the library, or enable a module and Bloom fetches what it needs."
              />
            ) : (
              <Card className="p-0">
                <ul className="divide-y">
                  {data.variants.map(item => (
                    <li
                      key={item.variant}
                      className="flex flex-wrap items-center gap-x-6 gap-y-2 px-(--space-card) py-4"
                    >
                      <div className="min-w-0 flex-1 basis-56">
                        <p className="font-medium">{name(item.model)}</p>
                        <p className="font-mono text-[0.8125rem] break-all text-muted-foreground">
                          {shortVariant(item.model, item.variant)}
                        </p>
                      </div>
                      {!item.complete ? (
                        <Badge variant="outline">Partial</Badge>
                      ) : item.roles.length > 0 ? (
                        <span className="min-w-0 font-mono text-[0.8125rem] break-words text-muted-foreground">
                          {item.roles.join(', ')}
                        </span>
                      ) : (
                        <Badge variant="outline">Unused</Badge>
                      )}
                      <span className="w-20 text-right tabular-nums">
                        {formatBytes(item.bytes)}
                      </span>
                    </li>
                  ))}
                </ul>
              </Card>
            )}
          </section>
        </div>
      )}
    </QueryView>
  );
}

export default function Models() {
  useCrumbs({label: 'Models'});
  const [params, setParams] = useSearchParams();
  return (
    <div className="page">
      <PageHeader
        title="Models"
        description="Bloom owns every model file and all inference. Modules share what is loaded."
      />
      <Tabs
        value={params.get('tab') ?? 'overview'}
        onValueChange={tab =>
          setParams(tab === 'overview' ? {} : {tab}, {replace: true})
        }
      >
        <TabsList>
          <TabsTrigger value="overview">Overview</TabsTrigger>
          <TabsTrigger value="library">Library</TabsTrigger>
          <TabsTrigger value="roles">Roles</TabsTrigger>
          <TabsTrigger value="storage">Storage</TabsTrigger>
        </TabsList>
        <TabsContent value="overview" className="space-y-(--space-section)">
          <HardwareSection />
          <LoadedSection />
        </TabsContent>
        <TabsContent value="library">
          <LibraryTab />
        </TabsContent>
        <TabsContent value="roles">
          <RolesTab />
        </TabsContent>
        <TabsContent value="storage">
          <StorageTab />
        </TabsContent>
      </Tabs>
    </div>
  );
}
