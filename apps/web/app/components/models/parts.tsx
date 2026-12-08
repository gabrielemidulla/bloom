import {
  CheckIcon,
  CircleAlertIcon,
  CircleCheckIcon,
  CircleDashedIcon,
  CircleSlashIcon,
  CpuIcon,
  DownloadIcon,
  EllipsisIcon,
  GaugeIcon,
  PlayIcon,
  ReplaceIcon,
  Trash2Icon,
  XIcon,
} from 'lucide-react';
import {useNavigate} from 'react-router';
import {toast} from 'sonner';

import {
  Advanced,
  Button,
  cn,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  Skeleton,
  Tooltip,
  useConfirm,
} from '@bloom/ui';
import {ModuleIcon} from '~/components/module-icon';
import {
  useCan,
  useCancelDownload,
  useDeleteStoredVariant,
  useDownloads,
  useHardware,
  useLoaded,
  useModules,
  useStartDownload,
  useStorage,
} from '~/data/queries';
import type {
  CatalogModel,
  CatalogVariant,
  Download,
  Module,
} from '~/data/types';
import {formatBytes} from '~/lib/format';

/** Bytes of all of a build's files. */
export const sizeOf = (variant: CatalogVariant) =>
  variant.source.files.reduce((sum, file) => sum + file.bytes, 0);

/** `qwen3.5-0.8b-q4_k_m` → `4-bit`: how finely a build keeps the weights. */
function bits(variant: string): string | undefined {
  const match = /[-_](?:q|iq)(\d)|[-_]f(16|32)\b|[-_]bf16\b/i.exec(variant);
  if (!match) return undefined;
  return `${match[1] ?? match[2] ?? 16}-bit`;
}

/** "Standard · 4-bit", "Sharper · 8-bit": a build, as people tell them apart. */
export function buildLabel(model: CatalogModel, variant: CatalogVariant) {
  const lowest = Math.min(...model.variants.map(v => v.quality));
  return [variant.quality > lowest ? 'Sharper' : 'Standard', bits(variant.id)]
    .filter(Boolean)
    .join(' · ');
}

/** "Gemma 4 12B", or "Gemma 4 12B · Sharper · 8-bit" when it has builds. */
export function variantName(model: CatalogModel, variant: CatalogVariant) {
  return model.variants.length > 1
    ? `${model.name} · ${buildLabel(model, variant)}`
    : model.name;
}

/** Where a build is: downloaded, on its way, stopped half-way or not here. */
export type VariantState =
  | {kind: 'downloaded'}
  | {kind: 'downloading'; download: Download}
  | {kind: 'failed'; download: Download}
  | {kind: 'partial'}
  | {kind: 'none'};

/** The state of each build, from the downloads and what is on disk. */
export function useVariantStates() {
  const downloads = useDownloads().data ?? [];
  const stored = useStorage().data?.variants ?? [];
  return (variant: CatalogVariant): VariantState => {
    if (variant.downloaded) return {kind: 'downloaded'};
    const latest = downloads
      .filter(item => item.variant === variant.id)
      .sort((a, b) => b.started_at.localeCompare(a.started_at))
      .at(0);
    if (latest?.status === 'running') {
      return {kind: 'downloading', download: latest};
    }
    if (latest?.status === 'failed') return {kind: 'failed', download: latest};
    const partial = stored.some(
      item => item.variant === variant.id && !item.complete,
    );
    return partial ? {kind: 'partial'} : {kind: 'none'};
  };
}

/** Module names by role (`voice.transcriber` → Voice). */
export function useRoleOwners() {
  const modules = useModules().data ?? [];
  return (roles: string[]) => {
    // `chat.default` is Bloom's default for chat, not the chat module's.
    const owners = [
      ...new Set(
        roles.map(role =>
          role.endsWith('.default') ? 'default' : role.split('.')[0],
        ),
      ),
    ];
    return owners.map(owner => ({
      id: owner,
      module: modules.find(module => module.id === owner),
    }));
  };
}

const ownerName = (owner: {id: string; module?: Module}) =>
  owner.module?.name ?? 'Defaults';

/** Who uses a model, as people say it: "Assistant, Voice". */
export function ownerNames(owners: Array<{id: string; module?: Module}>) {
  return [...new Set(owners.map(ownerName))].join(', ');
}

/** The modules using a model: their icons, overlapping, named on hover. */
export function UsedBy({roles}: {roles: string[]}) {
  const owners = useRoleOwners()(roles);
  if (owners.length === 0) return null;
  return (
    <Tooltip label={`Used by ${ownerNames(owners)}`}>
      <span tabIndex={0} className="flex -space-x-1.5">
        {owners.map(owner => (
          <span
            key={owner.id}
            className="flex size-6 items-center justify-center rounded-full border-2 border-background bg-muted [&_svg]:size-3"
          >
            {owner.module ? (
              <ModuleIcon name={owner.module.icon} />
            ) : (
              <GaugeIcon />
            )}
          </span>
        ))}
      </span>
    </Tooltip>
  );
}

// --- Fit --------------------------------------------------------------------

type Fit = {
  icon: React.ComponentType<{className?: string}>;
  text: string;
  tone?: 'success';
};

const gb = (mb: number) => `${Number((mb / 1024).toFixed(1))} GB`;

/** Says how a model's chosen build fits this machine, right now. */
export function useFit() {
  const loaded = useLoaded().data ?? [];
  const devices = useHardware().data?.devices ?? [];
  return (model: CatalogModel, variant: CatalogVariant): Fit => {
    const {fit} = variant;
    if (fit.kind === 'gpu') {
      const budget = devices.find(d => d.id === fit.device)?.budget_mb;
      const held = loaded
        .filter(item => item.device === fit.device && item.id !== variant.id)
        .reduce((sum, item) => sum + item.reserved_mb, 0);
      return budget !== undefined && held + (fit.memory_mb ?? 0) > budget
        ? {icon: CircleDashedIcon, text: 'Fits when others unload'}
        : {icon: CircleCheckIcon, text: 'Fits the GPU', tone: 'success'};
    }
    if (fit.kind === 'cpu') {
      return {
        icon: CpuIcon,
        text:
          variant.engine === 'speech' ? 'Runs on CPU' : 'Runs on CPU, slowly',
      };
    }
    const needs = model.variants
      .map(v => v.fit.memory_mb)
      .filter((mb): mb is number => mb !== null && mb !== undefined);
    return {
      icon: CircleSlashIcon,
      text: needs.length ? `Needs ${gb(Math.min(...needs))}` : 'Needs a GPU',
    };
  };
}

/** A fit, as an icon and a few words; the reason on hover. */
export function FitText({
  fit,
  reason,
  className,
}: {
  fit: Fit;
  reason: string;
  className?: string;
}) {
  const Icon = fit.icon;
  return (
    <Tooltip label={reason}>
      <span
        tabIndex={0}
        className={cn(
          'flex min-w-0 items-center gap-2 text-caption text-muted-foreground',
          className,
        )}
      >
        <Icon
          className={cn(
            'size-4 shrink-0',
            fit.tone === 'success' && 'text-success',
          )}
        />
        <span className="truncate">{fit.text}</span>
      </span>
    </Tooltip>
  );
}

// --- Download state ---------------------------------------------------------

/** A determinate ring, 20 px: how far a download has come. */
function Ring({value}: {value: number}) {
  const circumference = 2 * Math.PI * 8;
  return (
    <svg viewBox="0 0 20 20" className="size-5 shrink-0 -rotate-90">
      <circle
        cx="10"
        cy="10"
        r="8"
        fill="none"
        strokeWidth="2.5"
        className="stroke-muted"
      />
      <circle
        cx="10"
        cy="10"
        r="8"
        fill="none"
        strokeWidth="2.5"
        strokeLinecap="round"
        strokeDasharray={circumference}
        strokeDashoffset={circumference * (1 - value)}
        className="stroke-foreground transition-[stroke-dashoffset] duration-(--duration-slow) ease-out"
      />
    </svg>
  );
}

/** "4.2 MB/s · about 3 min left", from the average since it started. */
export function pace(download: Download): string {
  const seconds = (Date.now() - Date.parse(download.started_at)) / 1000;
  if (seconds < 1 || download.bytes_done === 0) return 'Starting…';
  const speed = download.bytes_done / seconds;
  const left = (download.bytes_total - download.bytes_done) / speed;
  const minutes = Math.round(left / 60);
  return `${formatBytes(speed)}/s · ${
    left < 60 ? 'under a minute' : `about ${minutes} min`
  } left`;
}

/** How far a download has come, 0–1. */
export const progressOf = (download: Download) =>
  download.bytes_done / Math.max(download.bytes_total, 1);

/** "42% · 1.1 of 2.7 GB", with the ring and the pace on hover. */
export function DownloadProgress({download}: {download: Download}) {
  const value = progressOf(download);
  return (
    <Tooltip label={pace(download)}>
      <span
        tabIndex={0}
        className="flex min-w-0 items-center gap-2 text-caption tabular-nums"
      >
        <Ring value={value} />
        <span className="truncate">
          {Math.floor(value * 100)}% · {formatBytes(download.bytes_done)} of{' '}
          {formatBytes(download.bytes_total)}
        </span>
      </span>
    </Tooltip>
  );
}

const MUTED = 'flex items-center gap-2 text-caption text-muted-foreground';

/**
 * A downloaded or partial build's menu: use it for a role, remove it (not
 * while a role uses it), or discard what a download left.
 */
export function VariantMenu({
  model,
  variant,
  partial,
}: {
  model: CatalogModel;
  variant: CatalogVariant;
  partial: boolean;
}) {
  const remove = useDeleteStoredVariant();
  const stored = useStorage().data?.variants.find(
    item => item.variant === variant.id,
  );
  const owners = useRoleOwners();
  const confirm = useConfirm();
  const navigate = useNavigate();
  const name = variantName(model, variant);
  const roles = partial ? [] : (stored?.roles ?? []);
  const bytes = partial
    ? (stored?.bytes ?? 0)
    : (stored?.frees_bytes ?? sizeOf(variant));
  // Another window of the model has the same files: removing frees nothing.
  const shared = !partial && stored?.frees_bytes === 0;

  async function discard() {
    const confirmed = await confirm({
      title: partial ? `Discard ${name}’s download?` : `Remove ${name}?`,
      message: partial
        ? `Frees ${formatBytes(bytes)}. Downloading it again starts over.`
        : `Frees ${formatBytes(bytes)}. You can download it again any time.`,
      confirmLabel: partial ? 'Discard' : 'Remove',
      destructive: true,
    });
    if (!confirmed) return;
    remove.mutate(variant.id, {
      onSuccess: ({freed_bytes: freed}) =>
        toast.success(`Freed ${formatBytes(freed)}`),
    });
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon-sm" aria-label={`More for ${name}`}>
          <EllipsisIcon />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="max-w-72">
        {!partial && (
          <Advanced>
            <DropdownMenuItem
              onSelect={() =>
                void navigate(`/models?tab=assignments&variant=${variant.id}`, {
                  viewTransition: true,
                })
              }
            >
              <ReplaceIcon />
              Use for…
            </DropdownMenuItem>
          </Advanced>
        )}
        {shared ? (
          <DropdownMenuItem disabled className="h-auto min-h-9 py-2">
            <span className="text-xs text-muted-foreground">
              Shares its files with another download, so removing it would free
              nothing.
            </span>
          </DropdownMenuItem>
        ) : (
          <DropdownMenuItem
            variant="destructive"
            disabled={roles.length > 0}
            onSelect={() => void discard()}
            className="h-auto min-h-9 py-2"
          >
            <Trash2Icon />
            <span>
              {partial ? 'Discard' : `Remove · frees ${formatBytes(bytes)}`}
              {roles.length > 0 && (
                <span className="block text-xs text-muted-foreground">
                  In use by {ownerNames(owners(roles))}. Reassign it first.
                </span>
              )}
            </span>
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/**
 * What can be done with a build now: download, cancel, resume, retry,
 * remove. Only the state shows for someone who may not manage models.
 */
export function VariantAction({
  model,
  variant,
  state,
  compact = false,
}: {
  model: CatalogModel;
  variant: CatalogVariant;
  state: VariantState;
  /** On a phone: the download button shows only the size. */
  compact?: boolean;
}) {
  const manage = useCan('models:manage');
  const start = useStartDownload();
  const cancel = useCancelDownload();
  const storage = useStorage().data;
  const name = variantName(model, variant);

  if (state.kind === 'downloaded') {
    const roles =
      storage?.variants.find(item => item.variant === variant.id)?.roles ?? [];
    return (
      <span className="flex items-center gap-3">
        <span className={MUTED}>
          <CheckIcon className="size-4" />
          {!compact && 'Downloaded'}
        </span>
        <UsedBy roles={roles} />
        {manage && (
          <VariantMenu model={model} variant={variant} partial={false} />
        )}
      </span>
    );
  }

  if (state.kind === 'downloading') {
    return (
      <span className="flex min-w-0 items-center gap-1">
        <DownloadProgress download={state.download} />
        {manage && (
          <Tooltip label="Cancel">
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={`Cancel downloading ${name}`}
              disabled={cancel.isPending}
              onClick={() => cancel.mutate(state.download.id)}
            >
              <XIcon />
            </Button>
          </Tooltip>
        )}
      </span>
    );
  }

  if (state.kind === 'failed') {
    return (
      <span className="flex items-center gap-1">
        <Tooltip label={state.download.error ?? 'The download failed.'}>
          <span tabIndex={0} className={MUTED}>
            <CircleAlertIcon className="size-4 text-destructive" />
            {compact ? (
              <span className="sr-only">Download failed</span>
            ) : (
              'Download failed'
            )}
          </span>
        </Tooltip>
        {manage && (
          <Button
            variant="ghost"
            size="sm"
            disabled={start.isPending}
            onClick={() => start.mutate(variant.id)}
          >
            Try again
          </Button>
        )}
      </span>
    );
  }

  if (!manage) return null;

  if (state.kind === 'partial') {
    return (
      <span className="flex items-center gap-1">
        <Button
          variant="secondary"
          size="sm"
          disabled={start.isPending}
          onClick={() => start.mutate(variant.id)}
        >
          <PlayIcon />
          {compact
            ? formatBytes(variant.missing_bytes)
            : `Resume · ${formatBytes(variant.missing_bytes)} left`}
        </Button>
        <VariantMenu model={model} variant={variant} partial />
      </span>
    );
  }

  const free = storage?.disk_free_bytes;
  const noRoom = free !== undefined && variant.missing_bytes > free;
  const tooBig = variant.fit.kind === 'none';
  const button = (
    <Button
      variant="secondary"
      size="sm"
      disabled={start.isPending || noRoom || tooBig}
      aria-label={`Download ${name}, ${formatBytes(variant.missing_bytes)}`}
      onClick={() => start.mutate(variant.id)}
    >
      <DownloadIcon />
      {compact
        ? formatBytes(variant.missing_bytes)
        : `Download · ${formatBytes(variant.missing_bytes)}`}
    </Button>
  );
  const why = noRoom
    ? `Needs ${formatBytes(variant.missing_bytes)}; ${formatBytes(free)} free.`
    : tooBig
      ? variant.fit.reason
      : undefined;
  // A disabled button takes no pointer: the tooltip sits on a wrapper.
  return why ? (
    <Tooltip label={why}>
      <span tabIndex={0} className="inline-flex">
        {button}
      </span>
    </Tooltip>
  ) : (
    button
  );
}

/** A list row while it loads: a plate, two lines and a pill. */
export function SkeletonRows({
  count,
  plate = 40,
}: {
  count: number;
  plate?: 28 | 40;
}) {
  return (
    <div className="divide-y">
      {Array.from({length: count}, (_, row) => (
        <div key={row} className="flex min-h-19 items-center gap-4 py-4">
          <Skeleton
            className={cn(
              'shrink-0 rounded-(--radius-item)',
              plate === 40 ? 'size-10' : 'size-7',
            )}
          />
          <div className="flex-1 space-y-2">
            <Skeleton className="h-4 w-40" />
            <Skeleton className="h-3.5 w-64 max-w-full" />
          </div>
          <Skeleton className="h-8 w-36 rounded-full max-sm:hidden" />
        </div>
      ))}
    </div>
  );
}
