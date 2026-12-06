import {
  CircleCheckIcon,
  CpuIcon,
  DownloadIcon,
  InfoIcon,
  MemoryStickIcon,
  PinIcon,
  PinOffIcon,
  WaypointsIcon,
} from 'lucide-react';

import {
  Advanced,
  Button,
  LeavesMachine,
  ModelMark,
  Progress,
  Skeleton,
  Spinner,
  Tooltip,
  useAdvanced,
  useConfirm,
} from '@bloom/ui';
import {EmptyState, ErrorState, Notice, SectionLabel} from '@bloom/ui/page';
import {capability} from '~/components/capability';
import {
  buildLabel,
  pace,
  SkeletonRows,
  useVariantStates,
  VariantAction,
  variantName,
} from '~/components/models/parts';
import {recommendedFor} from '~/components/models/recommend';
import {QueryView} from '~/components/states';
import {
  useBindRole,
  useCan,
  useCatalog,
  useDownloads,
  useHardware,
  useLoaded,
  useModules,
  usePinModel,
  useRoles,
  useUnloadModel,
} from '~/data/queries';
import type {Catalog, LoadedModel, Remote} from '~/data/types';
import {formatMemory} from '~/lib/format';

const TILE =
  'flex size-10 shrink-0 items-center justify-center rounded-(--radius-item) bg-muted [&_svg]:size-4';

/** "RTX 3060": the logo beside it says NVIDIA GeForce. */
const gpuName = (name: string) =>
  name.replace(/^NVIDIA\s+(GeForce\s+)?/i, '') || name;

/** A variant's build label, when its model has more than one build. */
function buildOf(catalog: Catalog | undefined, variantId?: string | null) {
  const model = catalog?.models.find(m =>
    m.variants.some(v => v.id === variantId),
  );
  const variant = model?.variants.find(v => v.id === variantId);
  return model && variant && model.variants.length > 1
    ? buildLabel(model, variant)
    : undefined;
}

/** A catalog model's name by its id, or the id when the catalog lacks it. */
function nameOf(catalog: Catalog | undefined, id: string | null) {
  return catalog?.models.find(model => model.id === id)?.name ?? id ?? '';
}

function Meter({
  icon,
  title,
  detail,
  used,
  total,
  holders,
}: {
  icon: React.ReactNode;
  title: string;
  detail: string;
  used: number;
  total: number;
  /** What holds the memory, e.g. "Qwen3.5 4B 3.1 GB". */
  holders: string[];
}) {
  return (
    <div className="flex flex-1 flex-col gap-5 p-(--space-card)">
      <div className="flex min-w-0 items-center gap-3">
        {icon}
        <div className="min-w-0">
          <p className="truncate font-medium">{title}</p>
          <Advanced>
            <p className="truncate text-caption text-muted-foreground">
              {detail}
            </p>
          </Advanced>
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
        {holders.length > 0 && (
          <Advanced>
            <p className="text-xs text-muted-foreground">
              {holders.join(' · ')}
            </p>
          </Advanced>
        )}
      </div>
    </div>
  );
}

function HardwareSection() {
  const hardware = useHardware();
  const loaded = useLoaded().data ?? [];
  const catalog = useCatalog().data;
  const holders = (device: string) =>
    loaded
      .filter(item => item.device === device)
      .map(
        item =>
          `${nameOf(catalog, item.model) || item.id} ${formatMemory(
            item.measured_mb ?? item.estimate_mb,
          )}`,
      );
  return (
    <QueryView
      query={hardware}
      skeleton={<Skeleton className="h-44 rounded-(--radius-card)" />}
    >
      {hw => (
        <div className="flex divide-border rounded-(--radius-card) border bg-card shadow-xs max-sm:flex-col max-sm:divide-y sm:divide-x">
          {hw.gpus.map(gpu => (
            <Meter
              key={gpu.index}
              icon={
                /nvidia/i.test(gpu.name) ? (
                  <ModelMark model={{logo: 'nvidia'}} />
                ) : (
                  <span className={TILE}>
                    <CpuIcon />
                  </span>
                )
              }
              title={gpuName(gpu.name)}
              detail="Graphics memory"
              used={gpu.total_mb - gpu.free_mb}
              total={gpu.total_mb}
              holders={holders(`cuda:${gpu.index}`)}
            />
          ))}
          <Meter
            icon={
              <span className={TILE}>
                <MemoryStickIcon />
              </span>
            }
            title="Memory"
            detail={[
              hw.cpu_name ?? hw.platform,
              `${hw.cpu_count} threads`,
            ].join(' · ')}
            used={hw.ram_total_mb - hw.ram_available_mb}
            total={hw.ram_total_mb}
            holders={holders('cpu')}
          />
        </div>
      )}
    </QueryView>
  );
}

/**
 * "Loaded · GPU · 2.1 GB · idle 3 min", or what it is doing instead; "8.6 GB
 * of 19.3 GB" when it was granted less than it wants.
 */
function loadedText(instance: LoadedModel): string {
  const size =
    instance.reserved_mb < instance.estimate_mb
      ? `${formatMemory(instance.reserved_mb)} of ${formatMemory(
          instance.estimate_mb,
        )}`
      : formatMemory(instance.measured_mb ?? instance.estimate_mb);
  const memory = `${instance.device === 'cpu' ? 'CPU' : 'GPU'} · ${size}`;
  if (instance.state === 'loading') return `Loading · ${memory}`;
  if (instance.state === 'stopping') return 'Unloading';
  if (instance.busy > 0) return `Loaded · ${memory} · in use`;
  if (instance.unloads_in === null) return `Loaded · ${memory}`;
  const idle = Math.max(0, instance.keep_alive - instance.unloads_in);
  return `Loaded · ${memory} · idle ${
    idle < 60 ? 'now' : `${Math.round(idle / 60)} min`
  }`;
}

function LoadedControls({instance}: {instance: LoadedModel}) {
  const pin = usePinModel();
  const unload = useUnloadModel();
  return (
    // Ghost buttons pad their text: the negative margin lines "Unload" up
    // with the plain text in the other rows.
    <span className="-mr-3 flex items-center gap-1">
      <Tooltip label={instance.pinned ? 'Let it unload' : 'Keep it loaded'}>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={instance.pinned ? 'Unpin' : 'Pin'}
          aria-pressed={instance.pinned}
          disabled={pin.isPending}
          onClick={() =>
            pin.mutate({id: instance.id, pinned: !instance.pinned})
          }
        >
          {instance.pinned ? <PinOffIcon /> : <PinIcon />}
        </Button>
      </Tooltip>
      <Button
        variant="ghost"
        size="sm"
        disabled={unload.isPending || instance.state !== 'ready'}
        onClick={() => unload.mutate(instance.id)}
      >
        Unload
      </Button>
    </span>
  );
}

/**
 * What a loaded model gave up to run, and why it loads again while it
 * does: one quiet line each, in the manager's words.
 */
function InstanceNotes({instance}: {instance: LoadedModel}) {
  if (instance.notes.length === 0) return null;
  return (
    <ul className="basis-full space-y-1.5 pl-14 text-caption text-muted-foreground">
      {instance.notes.map(note => (
        <li key={note.code} className="flex gap-2">
          <InfoIcon aria-hidden className="mt-0.5 size-3.5 shrink-0" />
          {note.message}
        </li>
      ))}
    </ul>
  );
}

/** A row of "Ready": what a role runs and whether it is loaded. */
function ReadyRow({
  label,
  model,
  build,
  instance,
  remote,
}: {
  label: string;
  model: {name: string; logo?: string; maker?: {name: string} | null};
  /** The build it runs, when it has more than one: "Sharper · 8-bit". */
  build?: string;
  instance?: LoadedModel;
  /** The cloud provider that answers instead of this machine. */
  remote?: Remote | null;
}) {
  const manage = useCan('models:manage');
  return (
    <li className="flex min-h-17 flex-wrap items-center gap-x-4 gap-y-2 py-3.5">
      <ModelMark model={model} />
      <div className="min-w-0 flex-1 basis-48">
        <p className="font-medium">{label}</p>
        <p className="truncate text-caption text-muted-foreground">
          {model.name}
          {build && <Advanced> · {build}</Advanced>}
        </p>
      </div>
      {remote ? (
        <LeavesMachine
          provider={remote.provider_name}
          host={remote.host}
          className="max-sm:w-full max-sm:pl-14"
        />
      ) : (
        <Advanced
          fallback={
            <span className="text-caption text-muted-foreground">
              {instance && instance.busy > 0 ? 'In use' : 'Ready'}
            </span>
          }
        >
          <span className="flex items-center gap-3 text-caption text-muted-foreground tabular-nums max-sm:w-full max-sm:justify-between max-sm:pl-14">
            {instance ? (
              <>
                <span className="flex items-center gap-2">
                  {instance.state !== 'ready' && (
                    <Spinner className="size-3.5" />
                  )}
                  {loadedText(instance)}
                </span>
                {manage && <LoadedControls instance={instance} />}
              </>
            ) : (
              'Loads on first use'
            )}
          </span>
        </Advanced>
      )}
      {instance && (
        <Advanced>
          <InstanceNotes instance={instance} />
        </Advanced>
      )}
    </li>
  );
}

function ReadySection() {
  const roles = useRoles();
  const loadedQuery = useLoaded();
  const loaded = loadedQuery.data ?? [];
  const catalog = useCatalog().data;
  const modules = useModules().data ?? [];
  return (
    <section>
      <SectionLabel icon={<CircleCheckIcon />}>Ready</SectionLabel>
      <QueryView query={roles} skeleton={<SkeletonRows count={3} />}>
        {list => {
          // Without what is loaded, every row would be a guess, and an
          // empty list a lie.
          if (loadedQuery.isError) {
            return (
              <ErrorState
                title="Couldn’t check which models are ready"
                error={loadedQuery.error}
                onRetry={() => loadedQuery.refetch()}
              />
            );
          }
          const system = list.filter(role => role.system && role.plan.model);
          const rows = system.map(role => ({
            key: role.role,
            ...capability(role.capability),
            model: catalog?.models.find(m => m.id === role.plan.model) ?? {
              name: nameOf(catalog, role.plan.model ?? null),
            },
            build: buildOf(catalog, role.plan.variant),
            instance: loaded.find(item => item.id === role.plan.variant),
            remote: null,
          }));
          // Every role a cloud model answers: what it is sent leaves.
          const remote = list.flatMap(role => {
            const answer = role.plan.remote;
            if (!answer) return [];
            const owner = modules.find(
              module => module.id === role.role.split('.')[0],
            );
            const {label, icon} = capability(role.capability);
            return [
              {
                key: role.role,
                label: role.system ? label : (owner?.name ?? role.role),
                icon,
                model: {
                  name: answer.name,
                  logo: answer.logo,
                  maker: {name: answer.provider_name},
                },
                build: undefined,
                instance: undefined,
                remote: answer,
              },
            ];
          });
          // Loaded for a module's own role: shown too, or it holds memory
          // unseen.
          const others = loaded
            .filter(item => !rows.some(row => row.instance === item))
            .map(item => {
              const model = catalog?.models.find(m => m.id === item.model);
              return {
                key: item.id,
                ...capability(model?.capability ?? ''),
                model: model ?? {name: item.id},
                build: buildOf(catalog, item.id),
                instance: item,
                remote: null,
              };
            });
          const all = [...remote, ...rows, ...others];
          return all.length === 0 ? (
            <EmptyState
              icon={<CircleCheckIcon />}
              title="No models yet"
              description="Download one in the library, or turn on a module."
            />
          ) : (
            <ul className="divide-y border-y">
              {all.map(row => (
                <ReadyRow
                  key={row.key}
                  label={row.label}
                  model={row.model}
                  build={row.build}
                  instance={row.instance}
                  remote={row.remote}
                />
              ))}
            </ul>
          );
        }}
      </QueryView>
    </section>
  );
}

/** What is downloading, with the same cell as the library. */
function DownloadingSection() {
  const advanced = useAdvanced();
  const downloadsQuery = useDownloads();
  const downloads = downloadsQuery.data ?? [];
  const catalog = useCatalog().data;
  const stateOf = useVariantStates();
  if (downloadsQuery.isError) {
    return (
      <section>
        <SectionLabel icon={<DownloadIcon />}>Downloading</SectionLabel>
        <ErrorState
          title="Couldn’t check the downloads"
          error={downloadsQuery.error}
          onRetry={() => downloadsQuery.refetch()}
        />
      </section>
    );
  }
  const running = downloads
    .filter(item => item.status === 'running')
    .flatMap(item => {
      const model = catalog?.models.find(m => m.id === item.model);
      const variant = model?.variants.find(v => v.id === item.variant);
      return model && variant ? [{model, variant, download: item}] : [];
    });
  if (running.length === 0) return null;
  return (
    <section>
      <SectionLabel icon={<DownloadIcon />}>Downloading</SectionLabel>
      <ul className="divide-y border-y">
        {running.map(({model, variant, download}) => (
          <li
            key={variant.id}
            className="flex min-h-17 flex-wrap items-center gap-x-4 gap-y-2 py-3.5"
          >
            <ModelMark model={model} />
            <div className="min-w-0 flex-1 basis-40">
              <p className="truncate font-medium">
                {advanced ? variantName(model, variant) : model.name}
              </p>
              <Advanced>
                <p className="truncate text-caption text-muted-foreground tabular-nums">
                  {pace(download)}
                </p>
              </Advanced>
            </div>
            <VariantAction
              model={model}
              variant={variant}
              state={stateOf(variant)}
            />
          </li>
        ))}
      </ul>
    </section>
  );
}

/**
 * In Simple, models an admin pinned in Advanced: said, and undone in one
 * step. Advanced shows them in Assignments instead.
 */
function HandPicked() {
  const manage = useCan('models:manage');
  const roles = useRoles().data ?? [];
  const catalog = useCatalog().data;
  const hardware = useHardware().data;
  const bind = useBindRole();
  const confirm = useConfirm();
  // A pick that is Bloom's own suggestion (setup's, say) changes nothing.
  const suggested = catalog && hardware && recommendedFor(catalog, hardware);
  const picked = roles.filter(
    role =>
      role.binding?.origin === 'admin' &&
      suggested &&
      role.binding.model !== suggested.get(role.role),
  );
  if (!manage || picked.length === 0) return null;

  async function letBloomChoose() {
    const confirmed = await confirm({
      title: 'Let Bloom choose the models?',
      message: 'It picks the best that fit this machine.',
      confirmLabel: 'Let Bloom choose',
    });
    if (!confirmed) return;
    for (const role of picked) {
      await bind.mutateAsync({role: role.role, variant: null});
    }
  }

  return (
    <Notice
      icon={<WaypointsIcon />}
      title={
        picked.length === 1
          ? '1 model was chosen by hand.'
          : `${picked.length} models were chosen by hand.`
      }
    >
      <Button
        variant="secondary"
        size="sm"
        disabled={bind.isPending}
        onClick={() => void letBloomChoose()}
      >
        Let Bloom choose
      </Button>
    </Notice>
  );
}

/** This machine's memory, and what each role runs on it. */
export function OverviewTab() {
  const advanced = useAdvanced();
  return (
    <div className="space-y-10">
      {!advanced && <HandPicked />}
      <HardwareSection />
      <DownloadingSection />
      <ReadySection />
    </div>
  );
}
