import {
  ArrowUpRightIcon,
  ChevronDownIcon,
  CircleCheckIcon,
  CircleSlashIcon,
  HardDriveDownloadIcon,
  RulerIcon,
  ScaleIcon,
  SearchIcon,
  SearchXIcon,
  SparklesIcon,
  TriangleAlertIcon,
} from 'lucide-react';
import {useState} from 'react';
import {Link, useSearchParams} from 'react-router';

import {
  Advanced,
  Badge,
  Button,
  cn,
  Input,
  MakerLogo,
  ModelFeatures,
  Progress,
  Skeleton,
  useAdvanced,
} from '@bloom/ui';
import {EmptyState, ErrorState, Notice, SectionLabel} from '@bloom/ui/page';
import {CAPABILITIES} from '~/components/capability';
import {
  buildLabel,
  FitText,
  progressOf,
  SkeletonRows,
  sizeOf,
  useFit,
  useVariantStates,
  VariantAction,
  type VariantState,
} from '~/components/models/parts';
import {useCan, useCatalog, useHardware, useStorage} from '~/data/queries';
import type {
  Capability,
  Catalog,
  CatalogModel,
  CatalogVariant,
  Hardware,
} from '~/data/types';
import {formatBytes} from '~/lib/format';

const ORDER: Capability[] = ['chat', 'embed', 'stt', 'tts', 'image'];

const RANK: Record<VariantState['kind'], number> = {
  downloaded: 4,
  downloading: 3,
  failed: 2,
  partial: 2,
  none: 0,
};

/**
 * The build a model's row offers: one already here or on its way, else the
 * best that fits.
 */
function pick(
  model: CatalogModel,
  stateOf: (variant: CatalogVariant) => VariantState,
): CatalogVariant {
  const rank = (variant: CatalogVariant) =>
    RANK[stateOf(variant).kind] * 10 +
    FIT_RANK[variant.fit.kind] * 2 +
    variant.quality / 100;
  return [...model.variants].sort((a, b) => rank(b) - rank(a))[0];
}

const FIT_RANK = {gpu: 2, cpu: 1, none: 0};

/** A model's best fit here: 2 on a GPU, 1 on the CPU, 0 not at all. */
const fitRank = (model: CatalogModel) =>
  Math.max(...model.variants.map(v => FIT_RANK[v.fit.kind]));

/**
 * The model each default role's first fitting tier names: what Bloom
 * suggests for this machine, whatever an admin has bound since.
 */
function recommendedFor(catalog: Catalog, hw: Hardware | undefined) {
  const gb = (mb: number) => mb / 1024;
  const vram = Math.max(0, ...(hw?.gpus ?? []).map(gpu => gb(gpu.total_mb)));
  const picks = Object.values(catalog.roles).flatMap(role => {
    const tier = role.tiers.find(tier => {
      const model = catalog.models.find(m => m.id === tier.model);
      return (
        model &&
        hw &&
        vram >= (tier.min_vram_gb ?? 0) &&
        gb(hw.ram_total_mb) >= (tier.min_ram_gb ?? 0) &&
        (!tier.device || hw.devices.some(d => d.kind === tier.device)) &&
        model.variants.some(
          v =>
            v.fit.kind !== 'none' &&
            (!tier.device ||
              (tier.device === 'cpu') === (v.fit.kind === 'cpu')),
        )
      );
    });
    return tier ? [tier.model] : [];
  });
  return new Set(picks);
}

/** "262K context". */
const context = (tokens: number) =>
  `${tokens >= 1000 ? `${Math.round(tokens / 1024)}K` : tokens} context`;

/** A filter chip: single select or a toggle, a 32 px pill. */
function Chip({
  on,
  icon,
  onClick,
  children,
}: {
  on: boolean;
  icon?: React.ReactNode;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={on}
      onClick={onClick}
      className={cn(
        'inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full border px-3.5 text-[0.8125rem] whitespace-nowrap text-muted-foreground transition-colors duration-(--duration-fast) hover:text-foreground [&_svg]:size-3.5',
        on &&
          'border-transparent bg-primary text-primary-foreground hover:text-primary-foreground',
      )}
    >
      {icon}
      {children}
    </button>
  );
}

function Builds({
  model,
  shown,
  stateOf,
}: {
  model: CatalogModel;
  shown: CatalogVariant;
  stateOf: (variant: CatalogVariant) => VariantState;
}) {
  const fitOf = useFit();
  return (
    <section>
      <SectionLabel className="mb-2">Builds</SectionLabel>
      <ul className="divide-y rounded-(--radius-card) border">
        {model.variants.map(variant => (
          <li
            key={variant.id}
            className="flex min-h-12 flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2 sm:grid sm:grid-cols-[minmax(0,1fr)_4.5rem_5.5rem_9.5rem_14rem]"
          >
            <span className="min-w-0 flex-1 basis-40">
              {buildLabel(model, variant)}
              {variant === shown && (
                <span className="ml-2 text-xs text-muted-foreground">
                  Default
                </span>
              )}
            </span>
            <span className="text-[0.8125rem] text-muted-foreground tabular-nums sm:text-right">
              {formatBytes(sizeOf(variant))}
            </span>
            <span className="text-[0.8125rem] text-muted-foreground tabular-nums max-sm:hidden">
              {typeof variant.fit.memory_mb === 'number' &&
                `needs ${Number((variant.fit.memory_mb / 1024).toFixed(1))} GB`}
            </span>
            <FitText fit={fitOf(model, variant)} reason={variant.fit.reason} />
            <span className="flex justify-end max-sm:ml-auto">
              <VariantAction
                model={model}
                variant={variant}
                state={stateOf(variant)}
              />
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Expanded({
  model,
  shown,
  stateOf,
}: {
  model: CatalogModel;
  shown: CatalogVariant;
  stateOf: (variant: CatalogVariant) => VariantState;
}) {
  const {license} = model;
  const repo = shown.source.hf_repo;
  return (
    <div className="space-y-4 pt-4 pb-2 motion-enter sm:pl-14">
      <p className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[0.8125rem] text-muted-foreground [&_svg]:size-3.5 [&_svg]:shrink-0">
        <span className="flex items-center gap-1.5">
          <ScaleIcon />
          {license.spdx} ·{' '}
          {license.commercial
            ? 'commercial use allowed'
            : 'not for commercial use'}
        </span>
        {model.context_max && (
          <>
            <span aria-hidden>·</span>
            <span className="flex items-center gap-1.5">
              <RulerIcon />
              {context(model.context_max)}
            </span>
          </>
        )}
        <span aria-hidden>·</span>
        <a
          href={`https://huggingface.co/${repo}`}
          target="_blank"
          rel="noreferrer"
          className="flex min-w-0 items-center gap-1.5 text-foreground underline-offset-4 hover:underline"
        >
          <MakerLogo
            model={{logo: 'huggingface'}}
            variant="bare"
            className="size-3.5"
          />
          <span className="truncate">{repo}</span>
          <ArrowUpRightIcon />
        </a>
      </p>
      {license.gated && (
        <p className="text-[0.8125rem] text-muted-foreground">
          Accept its licence on Hugging Face before downloading.
        </p>
      )}
      {model.details && (
        <p className="line-clamp-2 max-w-2xl text-sm">{model.details}</p>
      )}
      <Builds model={model} shown={shown} stateOf={stateOf} />
    </div>
  );
}

function ModelRow({
  model,
  recommended,
  stateOf,
}: {
  model: CatalogModel;
  recommended: boolean;
  stateOf: (variant: CatalogVariant) => VariantState;
}) {
  const [toggled, setOpen] = useState(false);
  // Simple offers one build per model: no details, no builds to pick.
  const advanced = useAdvanced();
  const open = advanced && toggled;
  const manage = useCan('models:manage');
  const fitOf = useFit();
  const shown = pick(model, stateOf);
  const state = stateOf(shown);
  const action = (compact: boolean) =>
    manage || state.kind !== 'none' ? (
      <VariantAction
        model={model}
        variant={shown}
        state={state}
        compact={compact}
      />
    ) : null;
  return (
    <li
      className={cn(
        'relative px-2 py-3.5 sm:px-3',
        advanced &&
          'cursor-pointer transition-colors duration-(--duration-fast) hover:bg-accent/50',
      )}
      onClick={event => {
        if (!advanced) return;
        // Buttons and links in the row do their own thing.
        if ((event.target as HTMLElement).closest('a, button, [role=menu]')) {
          return;
        }
        setOpen(value => !value);
      }}
    >
      <div
        className={cn(
          'grid min-h-12 grid-cols-[2.5rem_minmax(0,1fr)] items-center gap-x-4 gap-y-2',
          advanced
            ? 'sm:grid-cols-[2.5rem_minmax(0,1fr)_10.5rem_15rem_2rem]'
            : 'sm:grid-cols-[2.5rem_minmax(0,1fr)_10.5rem_15rem]',
        )}
      >
        <MakerLogo model={model} />
        <div className="min-w-0">
          <p className="flex items-center gap-2">
            <span className="truncate text-[0.9375rem] font-medium">
              {model.name}
            </span>
            {recommended && (
              <Badge variant="secondary" className="text-muted-foreground">
                <SparklesIcon />
                Recommended
              </Badge>
            )}
          </p>
          <p className="truncate text-[0.84375rem] text-muted-foreground">
            {model.maker?.name ?? 'Hugging Face'}
            <span className="max-sm:hidden"> · {model.description}</span>
          </p>
          <div className="mt-1.5 flex items-center gap-3 max-sm:hidden">
            <ModelFeatures features={model.features ?? []} />
            {!model.license.commercial && (
              <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
                <TriangleAlertIcon className="size-3.5 text-warning" />
                Non-commercial licence
              </span>
            )}
          </div>
        </div>
        <div className="col-start-2 flex min-w-0 items-center justify-between gap-3 sm:contents">
          <FitText fit={fitOf(model, shown)} reason={shown.fit.reason} />
          <div className="flex min-w-0 justify-end">
            <span className="max-sm:hidden">{action(false)}</span>
            <span className="sm:hidden">{action(true)}</span>
          </div>
        </div>
        <Advanced>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-expanded={open}
            aria-label={`${open ? 'Hide' : 'Show'} details of ${model.name}`}
            onClick={() => setOpen(value => !value)}
            className="max-sm:sr-only"
          >
            <ChevronDownIcon
              className={cn(
                'transition-transform duration-(--duration-fast)',
                open && 'rotate-180',
              )}
            />
          </Button>
        </Advanced>
      </div>
      {open && <Expanded model={model} shown={shown} stateOf={stateOf} />}
      {state.kind === 'downloading' && (
        <Progress
          value={progressOf(state.download)}
          label={`Downloading ${model.name}`}
          className="absolute inset-x-0 -bottom-px h-0.5 rounded-none bg-transparent"
        />
      )}
    </li>
  );
}

function LibrarySkeleton() {
  return (
    <>
      <div className="mb-6 flex gap-2">
        <Skeleton className="h-10 w-70 rounded-full" />
        <Skeleton className="h-8 w-16 self-center rounded-full max-sm:hidden" />
        <Skeleton className="h-8 w-20 self-center rounded-full max-sm:hidden" />
      </div>
      <SkeletonRows count={6} />
    </>
  );
}

/** The models Bloom can download, grouped by what they do. */
export function LibraryTab() {
  const catalog = useCatalog();
  const hardware = useHardware().data;
  const storage = useStorage().data;
  const stateOf = useVariantStates();
  const [params, setParams] = useSearchParams();
  const [query, setQuery] = useState(params.get('q') ?? '');
  const asked = params.get('capability');
  const [kind, setKind] = useState<Capability | undefined>(
    ORDER.find(name => name === asked),
  );
  const [downloaded, setDownloaded] = useState(false);
  const advanced = useAdvanced();
  const [fitsOnly, setFits] = useState(true);
  // Simple lists only what fits; Advanced may show everything.
  const fits = fitsOnly || !advanced;

  if (catalog.isPending) return <LibrarySkeleton />;
  if (catalog.isError) {
    return (
      <ErrorState
        title="Can’t reach the model manager"
        error={catalog.error}
        onRetry={() => void catalog.refetch()}
      />
    );
  }
  const {models} = catalog.data;
  const recommended = recommendedFor(catalog.data, hardware);
  const words = query.trim().toLowerCase();
  const matches = (model: CatalogModel, withFit: boolean) =>
    (!kind || model.capability === kind) &&
    (!downloaded || model.variants.some(v => v.downloaded)) &&
    (!withFit || model.variants.some(v => v.fit.kind !== 'none')) &&
    `${model.name} ${model.maker?.name ?? ''} ${model.description}`
      .toLowerCase()
      .includes(words);
  const shown = models.filter(model => matches(model, fits));
  const kinds = ORDER.filter(name =>
    models.some(model => model.capability === name),
  );
  const order = (a: CatalogModel, b: CatalogModel) => {
    const here = (m: CatalogModel) =>
      m.variants.some(v => v.downloaded) ? 1 : 0;
    return (
      here(b) - here(a) ||
      fitRank(b) - fitRank(a) ||
      sizeOf(pick(b, stateOf)) - sizeOf(pick(a, stateOf))
    );
  };
  const groups = (kind ? [kind] : kinds)
    .map(name => ({
      name,
      models: shown.filter(model => model.capability === name).sort(order),
    }))
    .filter(group => group.models.length > 0);
  const free = storage?.disk_free_bytes;
  const tight =
    free !== undefined &&
    models.some(model =>
      model.variants.some(v => !v.downloaded && v.missing_bytes > free),
    );
  const toggles = (
    <>
      <Chip
        on={downloaded}
        icon={<HardDriveDownloadIcon />}
        onClick={() => setDownloaded(value => !value)}
      >
        Downloaded
      </Chip>
      <Advanced>
        <Chip
          on={fits}
          icon={<CircleCheckIcon />}
          onClick={() => setFits(value => !value)}
        >
          Fits
        </Chip>
      </Advanced>
    </>
  );
  function clear() {
    setQuery('');
    setKind(undefined);
    setDownloaded(false);
    setFits(true);
    setParams(next => {
      next.delete('q');
      next.delete('capability');
      return next;
    });
  }

  return (
    <>
      <div className="mb-6 space-y-3">
        <div className="flex items-center gap-2">
          <div className="relative w-full sm:w-70">
            <SearchIcon className="pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              type="search"
              aria-label="Search models"
              placeholder="Search models"
              value={query}
              onChange={event => setQuery(event.target.value)}
              className="rounded-full pl-10"
            />
          </div>
          <div className="ml-auto flex gap-1.5 max-sm:hidden">{toggles}</div>
        </div>
        <div
          role="toolbar"
          aria-label="Filter models"
          className="flex gap-1.5 max-sm:-mx-(--space-page) max-sm:overflow-x-auto max-sm:px-(--space-page) max-sm:[mask-image:linear-gradient(to_right,transparent,black_1rem,black_calc(100%-1.5rem),transparent)] max-sm:[scrollbar-width:none]"
        >
          <Chip on={!kind} onClick={() => setKind(undefined)}>
            All
          </Chip>
          {kinds.map(name => {
            const {label, icon: Icon} = CAPABILITIES[name];
            return (
              <Chip
                key={name}
                on={kind === name}
                icon={<Icon />}
                onClick={() => setKind(name)}
              >
                {label}
              </Chip>
            );
          })}
          <span className="flex gap-1.5 pl-2 sm:hidden">{toggles}</span>
        </div>
      </div>
      {tight && free !== undefined && (
        <Notice
          className="mb-6"
          title={`${formatBytes(free)} free. Larger downloads are off.`}
        >
          <Button variant="secondary" size="sm" asChild>
            <Link to="/models?tab=storage" viewTransition>
              Open Storage
            </Link>
          </Button>
        </Notice>
      )}
      {groups.length === 0 ? (
        fits && models.some(model => matches(model, false)) ? (
          <EmptyState
            icon={<CircleSlashIcon />}
            title="Nothing here fits this machine"
            description={
              advanced ? 'Turn off Fits to see everything.' : undefined
            }
            action={
              <Advanced>
                <Button variant="ghost" onClick={() => setFits(false)}>
                  Show all
                </Button>
              </Advanced>
            }
          />
        ) : (
          <EmptyState
            icon={<SearchXIcon />}
            title="No models match"
            action={
              <Button variant="ghost" onClick={clear}>
                Clear filters
              </Button>
            }
          />
        )
      ) : (
        <div className="space-y-8">
          {groups.map(group => {
            const {label, icon: Icon} = CAPABILITIES[group.name];
            // One "Recommended" per section: the default role's pick.
            const first = group.models.find(model => recommended.has(model.id));
            return (
              <section key={group.name}>
                <SectionLabel icon={<Icon />}>
                  {label} · {group.models.length}
                </SectionLabel>
                <ul className="divide-y border-y max-sm:-mx-2">
                  {group.models.map(model => (
                    <ModelRow
                      key={model.id}
                      model={model}
                      recommended={model === first}
                      stateOf={stateOf}
                    />
                  ))}
                </ul>
              </section>
            );
          })}
        </div>
      )}
    </>
  );
}
