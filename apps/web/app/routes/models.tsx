import {CheckIcon, DownloadIcon, PinIcon, XIcon} from 'lucide-react';
import {useSearchParams} from 'react-router';
import {toast} from 'sonner';

import {CAPABILITIES} from '~/components/capability';
import {useConfirm} from '~/components/confirm';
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
  useCurrentUser,
  useDownloads,
  useHardware,
  useLoaded,
  usePinModel,
  useReclaimStorage,
  useRoles,
  useStartDownload,
  useStorage,
  useUnloadModel,
} from '~/data/queries';
import type {
  Capability,
  CatalogModel,
  CatalogVariant,
  LoadedModel,
  RoleBinding,
} from '~/data/types';
import {formatBytes, formatRelative} from '~/lib/format';
import {cn} from '~/lib/utils';

const UNBOUND = 'none';

function useIsAdmin() {
  return useCurrentUser().role === 'admin';
}

function rows(count: number, className: string) {
  return (
    <div className="space-y-4">
      {Array.from({length: count}, (_, row) => (
        <Skeleton key={row} className={cn('rounded-xl', className)} />
      ))}
    </div>
  );
}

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
      <div className="space-y-1">
        <CardDescription>{detail}</CardDescription>
        <CardTitle className="truncate">{title}</CardTitle>
      </div>
      <div className="space-y-2.5">
        <p>
          <span className="text-2xl font-semibold tracking-tight">
            {formatBytes(used)}
          </span>{' '}
          <span className="text-muted-foreground">
            of {formatBytes(total)} in use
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
        {({gpus, ram, cpu}) => (
          <div className="grid gap-4 sm:grid-cols-2">
            {gpus.map(gpu => (
              <Meter
                key={gpu.id}
                title={gpu.name}
                detail="GPU memory"
                used={gpu.vramUsedBytes}
                total={gpu.vramTotalBytes}
              />
            ))}
            <Meter
              title={`${cpu.name} · ${cpu.threads} threads`}
              detail="System memory"
              used={ram.usedBytes}
              total={ram.totalBytes}
            />
          </div>
        )}
      </QueryView>
    </section>
  );
}

function LoadedRow({model}: {model: LoadedModel}) {
  const admin = useIsAdmin();
  const pin = usePinModel();
  const unload = useUnloadModel();
  return (
    <li className="flex flex-wrap items-center gap-x-6 gap-y-3 p-(--space-card)">
      <div className="min-w-0 flex-1 basis-64 space-y-1.5">
        <div className="flex flex-wrap items-center gap-2.5">
          <p className="font-medium">{model.name}</p>
          {model.busy ? (
            <Badge variant="success">
              <span className="size-1.5 rounded-full bg-current" />
              In use
            </Badge>
          ) : (
            <Badge variant="outline">
              Used {formatRelative(model.lastUsedAt)}
            </Badge>
          )}
        </div>
        <p className="text-muted-foreground">
          {formatBytes(model.memoryBytes)} on {model.device} ·{' '}
          <span className="font-mono text-[0.8125rem]">
            {model.roles.join(', ')}
          </span>
        </p>
      </div>
      <div className="flex items-center gap-2">
        <Tooltip
          label={
            model.pinned
              ? 'Pinned: stays loaded. Click to unpin.'
              : 'Pin to keep it loaded'
          }
        >
          <Button
            variant={model.pinned ? 'secondary' : 'ghost'}
            size="icon"
            aria-label={model.pinned ? 'Unpin' : 'Pin'}
            aria-pressed={model.pinned}
            disabled={!admin}
            onClick={() => pin.mutate({id: model.id, pinned: !model.pinned})}
          >
            <PinIcon className={cn(model.pinned && 'fill-current')} />
          </Button>
        </Tooltip>
        <Button
          variant="secondary"
          disabled={!admin || unload.isPending}
          onClick={() => unload.mutate(model.id)}
        >
          Unload
        </Button>
      </div>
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
        {models =>
          models.length === 0 ? (
            <EmptyState
              title="Nothing is loaded"
              description="A model loads the first time a module needs it, and leaves memory a few minutes after its last use."
            />
          ) : (
            <Card className="p-0">
              <ul className="divide-y">
                {models.map(model => (
                  <LoadedRow key={model.id} model={model} />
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
  CatalogVariant['fit'],
  {label: string; variant: 'success' | 'secondary' | 'destructive'}
> = {
  gpu: {label: 'Fits the GPU', variant: 'success'},
  cpu: {label: 'Runs on CPU', variant: 'secondary'},
  none: {label: 'Too large', variant: 'destructive'},
};

function VariantRow({variant}: {variant: CatalogVariant}) {
  const admin = useIsAdmin();
  const download = useDownloads().data?.find(
    item => item.variantId === variant.id,
  );
  const start = useStartDownload();
  const cancel = useCancelDownload();
  const fit = FITS[variant.fit];
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-2.5 py-3.5 first:pt-0 last:pb-0">
      <div className="min-w-0 flex-1 basis-44 space-y-1">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="font-mono text-[0.8125rem] font-medium">
            {variant.label}
          </span>
          <Tooltip label={variant.fitReason}>
            <Badge variant={fit.variant} tabIndex={variant.fitReason ? 0 : -1}>
              {fit.label}
            </Badge>
          </Tooltip>
        </div>
        <p className="text-[0.8125rem] text-muted-foreground">
          {formatBytes(variant.sizeBytes)} on disk ·{' '}
          {formatBytes(variant.memoryBytes)} in memory
        </p>
      </div>
      {download ? (
        <Button
          variant="secondary"
          size="sm"
          onClick={() => cancel.mutate(download.id)}
        >
          <XIcon />
          Cancel
        </Button>
      ) : variant.downloaded ? (
        <span className="flex h-8 items-center gap-1.5 text-muted-foreground">
          <CheckIcon className="size-4" />
          Downloaded
        </span>
      ) : (
        variant.fit !== 'none' && (
          <Button
            variant="secondary"
            size="sm"
            disabled={!admin || start.isPending}
            onClick={() => start.mutate({variantId: variant.id})}
          >
            <DownloadIcon />
            Download
          </Button>
        )
      )}
      {download && (
        <div className="flex basis-full items-center gap-3 motion-enter">
          <Progress
            className="flex-1"
            value={download.receivedBytes / download.totalBytes}
            label={`Downloading ${variant.label}`}
          />
          <p className="w-32 text-right text-xs text-muted-foreground tabular-nums">
            {formatBytes(download.receivedBytes)} of{' '}
            {formatBytes(download.totalBytes)}
          </p>
        </div>
      )}
    </li>
  );
}

function ModelCard({model}: {model: CatalogModel}) {
  return (
    <Card className="flex flex-col gap-5">
      <div className="space-y-1.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>{model.name}</CardTitle>
          <Badge variant="outline">{model.license}</Badge>
        </div>
        <CardDescription>{model.description}</CardDescription>
      </div>
      <ul className="divide-y border-t pt-3.5">
        {model.variants.map(variant => (
          <VariantRow key={variant.id} variant={variant} />
        ))}
      </ul>
    </Card>
  );
}

function LibraryTab() {
  const catalog = useCatalog();
  return (
    <QueryView query={catalog} skeleton={rows(3, 'h-40')}>
      {models =>
        models.length === 0 ? (
          <EmptyState
            title="The catalog is empty"
            description="Bloom ships with a curated catalog in catalog/*.yaml. Add entries there and they appear here."
          />
        ) : (
          <div className="space-y-(--space-section)">
            {(Object.keys(CAPABILITIES) as Capability[])
              .map(capability => ({
                capability,
                group: models.filter(model => model.capability === capability),
              }))
              .filter(({group}) => group.length > 0)
              .map(({capability, group}) => (
                <section key={capability}>
                  <SectionTitle title={CAPABILITIES[capability].label} />
                  <div className="grid gap-4 lg:grid-cols-2">
                    {group.map(model => (
                      <ModelCard key={model.id} model={model} />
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
  binding,
  catalog,
}: {
  binding: RoleBinding;
  catalog: CatalogModel[];
}) {
  const admin = useIsAdmin();
  const bind = useBindRole();
  const options = catalog
    .filter(model => model.capability === binding.capability)
    .flatMap(model =>
      model.variants
        .filter(variant => variant.downloaded)
        .map(variant => ({
          id: variant.id,
          label: `${model.name} · ${variant.label}`,
        })),
    );
  return (
    <li className="flex flex-wrap items-center gap-x-6 gap-y-3 p-(--space-card)">
      <div className="min-w-0 flex-1 basis-56 space-y-1">
        <p className="font-mono text-[0.8125rem] font-medium">{binding.role}</p>
        <p className="text-muted-foreground">
          {CAPABILITIES[binding.capability].label} ·{' '}
          {binding.moduleId ? 'Module slot' : 'System default'}
        </p>
      </div>
      <Select
        value={binding.variantId ?? UNBOUND}
        disabled={!admin || bind.isPending}
        onValueChange={value =>
          bind.mutate({
            role: binding.role,
            variantId: value === UNBOUND ? null : value,
          })
        }
      >
        <SelectTrigger className="w-full sm:w-80" aria-label="Bound model">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={UNBOUND}>Not bound</SelectItem>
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
        description="Modules ask for a role, never a model. Two roles bound to the same model share one loaded copy."
      />
      <QueryView query={roles} skeleton={rows(4, 'h-20')}>
        {bindings =>
          bindings.length === 0 ? (
            <EmptyState
              title="No roles yet"
              description="Roles appear when you download a first model or enable a module that needs one."
            />
          ) : (
            <Card className="p-0">
              <ul className="divide-y">
                {bindings.map(binding => (
                  <RoleRow
                    key={binding.role}
                    binding={binding}
                    catalog={catalog.data ?? []}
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
      {({usedBytes, freeDiskBytes, reclaimableBytes, items}) => (
        <div className="space-y-(--space-section)">
          <Card className="flex flex-wrap items-center justify-between gap-6">
            <dl className="flex flex-wrap gap-x-12 gap-y-5">
              {[
                ['Models on disk', usedBytes],
                ['Free on disk', freeDiskBytes],
                ['Not used by any role', reclaimableBytes],
              ].map(([label, bytes]) => (
                <div key={label} className="space-y-1">
                  <dt className="text-muted-foreground">{label}</dt>
                  <dd className="text-2xl font-semibold tracking-tight">
                    {formatBytes(Number(bytes))}
                  </dd>
                </div>
              ))}
            </dl>
            <Button
              variant="secondary"
              disabled={!admin || reclaimableBytes === 0 || reclaim.isPending}
              onClick={() => free(reclaimableBytes)}
            >
              {reclaimableBytes > 0
                ? `Free ${formatBytes(reclaimableBytes)}`
                : 'Nothing to free'}
            </Button>
          </Card>
          <section>
            <SectionTitle title="Downloaded models" />
            {items.length === 0 ? (
              <EmptyState
                title="No models downloaded"
                description="Pick one from the library, or enable a module and Bloom fetches what it needs."
              />
            ) : (
              <Card className="p-0">
                <ul className="divide-y">
                  {items.map(item => (
                    <li
                      key={item.variantId}
                      className="flex flex-wrap items-center gap-x-6 gap-y-2 px-(--space-card) py-4"
                    >
                      <p className="min-w-0 flex-1 basis-56 font-medium">
                        {item.name}
                      </p>
                      {item.roles.length > 0 ? (
                        <span className="font-mono text-[0.8125rem] text-muted-foreground">
                          {item.roles.join(', ')}
                        </span>
                      ) : (
                        <Badge variant="outline">Unused</Badge>
                      )}
                      <span className="w-20 text-right tabular-nums">
                        {formatBytes(item.sizeBytes)}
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
