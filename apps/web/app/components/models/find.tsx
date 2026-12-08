import {
  CheckIcon,
  CircleAlertIcon,
  DownloadIcon,
  HeartIcon,
  KeyRoundIcon,
  LibraryBigIcon,
  ListFilterIcon,
  SearchIcon,
  SearchXIcon,
  SettingsIcon,
  ThumbsUpIcon,
  Trash2Icon,
  XIcon,
} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';
import {useSearchParams} from 'react-router';
import {toast} from 'sonner';

import {
  Advanced,
  Art,
  Badge,
  BrandLogo,
  Button,
  Checkbox,
  Chip,
  cn,
  InfoHint,
  Input,
  ModelMark,
  Popover,
  PopoverContent,
  PopoverTrigger,
  Progress,
  Segmented,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Skeleton,
  Tooltip,
  useAdvanced,
  useConfirm,
} from '@bloom/ui';
import {EmptyState, ErrorState, SectionLabel} from '@bloom/ui/page';
import {useDebounced} from '~/components/chats';
import {
  cardsOf,
  type Kind,
  type Level,
  levelsUpTo,
  type LoraType,
  type Period,
  readFind,
  type Sort,
  SORTS_OF,
  type Source,
} from '~/components/models/find-params';
import {
  importOf,
  importProgress,
  LoraPicture,
  LoraSheet,
  SOURCES,
  TriggerWords,
} from '~/components/models/lora-sheet';
import {LoraSettings} from '~/components/models/lora-settings';
import {SkeletonRows} from '~/components/models/parts';
import {
  type LibraryFilters,
  useCan,
  useDeleteLora,
  useLibraryEntries,
  useLibraryImports,
  useLibrarySearch,
  useLibrarySettings,
} from '~/data/queries';
import type {LibraryCard, LibraryEntry, LibraryImport} from '~/data/types';
import {ApiError} from '~/data/types';
import {formatBytes, formatCount, formatRelative} from '~/lib/format';

const SOURCE_OPTIONS = (Object.keys(SOURCES) as Source[]).map(value => ({
  value,
  label: SOURCES[value],
  icon: <BrandLogo name={value === 'hf' ? 'huggingface' : value} size={20} />,
}));

const KIND_OPTIONS: Array<{value: Kind; label: string}> = [
  {value: 'lora', label: 'LoRAs'},
  {value: 'checkpoint', label: 'Checkpoints'},
];
// What each kind is called in a sentence.
const NOUNS: Record<Kind, string> = {lora: 'LoRAs', checkpoint: 'checkpoints'};

const SORTS: Record<Sort, string> = {
  downloads: 'Most downloaded',
  likes: 'Most liked',
  trending: 'Trending',
  newest: 'Newest',
  updated: 'Recently updated',
};
// Civitai only: Hugging Face counts downloads over the last 30 days.
const PERIODS: Record<Period, string> = {
  all: 'All time',
  year: 'This year',
  month: 'This month',
  week: 'This week',
  day: 'Today',
};
// Civitai only: Hugging Face does not tell kinds of LoRA apart.
const TYPES: Array<{value: LoraType | 'any'; label: string}> = [
  {value: 'any', label: 'Any'},
  {value: 'lora', label: 'LoRA'},
  {value: 'locon', label: 'LoCon'},
  {value: 'dora', label: 'DoRA'},
];

// Each search reaches Civitai or Hugging Face: wait for a pause in typing.
const SEARCH_DELAY_MS = 400;
// How far below the last card the next page starts loading.
const AHEAD = '800px';
// What a source takes as a tag or an account: letters, digits and a few
// marks; anything else is dropped as it is typed.
const TAG = /[^\p{L}\p{N}_ .-]/gu;
const ACCOUNT = /[^\p{L}\p{N}_.-]/gu;

const GRID = 'grid grid-cols-2 gap-x-4 gap-y-6 sm:grid-cols-3 lg:grid-cols-4';

/** Family, size: what a card says under its name. */
const facts = (card: {family_name?: string | null; bytes?: number | null}) =>
  [card.family_name, typeof card.bytes === 'number' && formatBytes(card.bytes)]
    .filter(Boolean)
    .join(' · ');

/** A count at a glance, said in full to a screen reader. */
function Stat({
  icon: Icon,
  count,
  what,
}: {
  icon: typeof DownloadIcon;
  count: number;
  what: string;
}) {
  const said = `${formatCount(count, true)} ${what}`;
  return (
    <span className="inline-flex items-center gap-1" title={said}>
      <Icon aria-hidden className="size-3.5" />
      <span aria-hidden>{formatCount(count)}</span>
      <span className="sr-only">{said}</span>
    </span>
  );
}

/** Downloads, likes and when it last changed, as the source counts them. */
function CardStats({card}: {card: LibraryCard}) {
  const hf = card.source === 'hf';
  const stats = [
    typeof card.downloads === 'number' && (
      <Stat
        key="downloads"
        icon={DownloadIcon}
        count={card.downloads}
        what={hf ? 'downloads last month' : 'downloads'}
      />
    ),
    typeof card.likes === 'number' && (
      <Stat
        key="likes"
        icon={hf ? HeartIcon : ThumbsUpIcon}
        count={card.likes}
        what="likes"
      />
    ),
    card.updated_at && (
      <time
        key="when"
        dateTime={card.updated_at}
        className="truncate max-sm:hidden"
      >
        {formatRelative(card.updated_at)}
      </time>
    ),
  ].filter(Boolean);
  if (!stats.length) return null;
  return (
    <p className="flex min-w-0 items-center gap-3 text-caption text-muted-foreground tabular-nums">
      {stats}
    </p>
  );
}

function ResultCard({card, onOpen}: {card: LibraryCard; onOpen: () => void}) {
  return (
    <li className="group relative min-w-0 motion-enter">
      <LoraPicture
        card={card}
        className="aspect-[3/4] rounded-(--radius-card) transition-transform duration-(--duration-base) ease-out group-hover:scale-[1.01]"
      />
      {card.added && (
        <Badge
          variant="secondary"
          className="absolute top-2.5 right-2.5 bg-background/80 backdrop-blur-sm"
        >
          <CheckIcon />
          Added
        </Badge>
      )}
      <div className="mt-3 min-w-0 space-y-1">
        <button
          type="button"
          onClick={onOpen}
          className="block w-full truncate text-left text-body font-medium after:absolute after:inset-0 after:rounded-(--radius-card) focus-visible:outline-none focus-visible:after:outline-2 focus-visible:after:outline-ring"
        >
          {card.name}
        </button>
        <p className="truncate text-caption text-muted-foreground">
          {[card.creator, facts(card)].filter(Boolean).join(' · ')}
        </p>
        <CardStats card={card} />
        <TriggerWords words={card.trained_words} limit={2} />
      </div>
    </li>
  );
}

function GridSkeleton() {
  return (
    <ul className={GRID} aria-hidden>
      {Array.from({length: 8}, (_, index) => (
        <li key={index} className="space-y-3">
          <Skeleton className="aspect-[3/4] rounded-(--radius-card)" />
          <Skeleton className="h-4 w-3/4" />
          <Skeleton className="h-3.5 w-1/2" />
        </li>
      ))}
    </ul>
  );
}

/**
 * What went wrong with a search. The model manager's detail says what to
 * do; a busy source gets a title that says it is not Bloom.
 */
function SearchProblem({error, retry}: {error: Error; retry: () => void}) {
  const busy =
    error instanceof ApiError && error.problem.code === 'source_rate_limited';
  return (
    <ErrorState
      title={busy ? 'The source is busy' : 'The search didn’t work'}
      error={error}
      onRetry={retry}
    />
  );
}

/**
 * The next page, loaded as it comes into view while pages keep adding
 * cards; a button too, for the keyboard, for a browser that does not say
 * what is in view, and after a page that added nothing, so a source that
 * keeps sending empty pages is not asked again and again unseen.
 */
function LoadMore({
  loading,
  auto,
  label = 'Load more',
  onLoad,
}: {
  loading: boolean;
  auto: boolean;
  label?: string;
  onLoad: () => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const load = useRef(onLoad);
  load.current = onLoad;
  useEffect(() => {
    const node = ref.current;
    if (
      !node ||
      loading ||
      !auto ||
      typeof IntersectionObserver === 'undefined'
    ) {
      return;
    }
    // The page scrolls inside the layout, not the window: only with it as
    // the root does the margin reach below what is shown.
    let root = node.parentElement;
    while (root && !/auto|scroll/.test(getComputedStyle(root).overflowY)) {
      root = root.parentElement;
    }
    const observer = new IntersectionObserver(
      ([entry]) => entry.isIntersecting && load.current(),
      {root, rootMargin: AHEAD},
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [loading, auto]);
  return (
    <div ref={ref} className="flex justify-center">
      <Button variant="secondary" disabled={loading} onClick={onLoad}>
        {loading ? 'Loading' : label}
      </Button>
    </div>
  );
}

function Results({
  filters,
  onOpen,
  onClear,
}: {
  filters: LibraryFilters;
  onOpen: (card: LibraryCard) => void;
  /** Clears the search and its filters, when any is set. */
  onClear?: () => void;
}) {
  const search = useLibrarySearch(filters);
  if (search.isPending) return <GridSkeleton />;
  // A page after the first that fails keeps the ones shown.
  if (search.isError && !search.isFetchNextPageError) {
    return (
      <SearchProblem error={search.error} retry={() => void search.refetch()} />
    );
  }
  const {cards, grew} = cardsOf(search.data.pages);
  const more = search.hasNextPage && !search.isFetchNextPageError;
  const noun = NOUNS[filters.kind ?? 'lora'];
  if (!cards.length && more) {
    // Nothing Bloom can use yet, but the source has more to look through.
    return (
      <div className="space-y-4 py-10 text-center">
        <p className="text-muted-foreground">
          Nothing Bloom can use on {SOURCES[filters.source!]} so far.
        </p>
        <LoadMore
          loading={search.isFetching}
          auto={false}
          label="Keep looking"
          onLoad={() => void search.fetchNextPage()}
        />
      </div>
    );
  }
  if (!cards.length && !search.isFetchNextPageError) {
    return (
      <EmptyState
        icon={<SearchXIcon />}
        title={`No ${noun} match`}
        description={`${SOURCES[filters.source!]} has none Bloom can use for this search.`}
        action={
          onClear && (
            <Button variant="ghost" onClick={onClear}>
              Clear search
            </Button>
          )
        }
      />
    );
  }
  return (
    <div className="space-y-8">
      <ul className={GRID} aria-busy={search.isFetching}>
        {cards.map(card => (
          <ResultCard
            key={`${card.source}:${card.id}`}
            card={card}
            onOpen={() => onOpen(card)}
          />
        ))}
      </ul>
      {search.isFetchNextPageError && (
        <SearchProblem
          error={search.error!}
          retry={() => void search.fetchNextPage()}
        />
      )}
      {more && (
        <LoadMore
          loading={search.isFetching}
          auto={grew}
          onLoad={() => void search.fetchNextPage()}
        />
      )}
    </div>
  );
}

// Kept for the tab's session: the hint is not worth seeing again until
// the next visit.
const HINT_DISMISSED = 'bloom.find.civitai-key-hint';

/**
 * For an admin with no Civitai key: Civitai lets many of its files go
 * only to people signed in, which a card cannot say until it is opened.
 */
function KeyHint({onAdd}: {onAdd: () => void}) {
  const [shown, setShown] = useState(() => {
    try {
      return sessionStorage.getItem(HINT_DISMISSED) === null;
    } catch {
      return true;
    }
  });
  if (!shown) return null;
  function dismiss() {
    setShown(false);
    try {
      sessionStorage.setItem(HINT_DISMISSED, '1');
    } catch {
      // Without storage it comes back on the next visit, no more.
    }
  }
  // Its own margin, not the page's gap: it belongs to the results below.
  return (
    <div className="mb-4 flex items-start gap-2 text-caption text-muted-foreground">
      <KeyRoundIcon aria-hidden className="mt-0.5 size-3.5 shrink-0" />
      <p className="min-w-0">
        Many Civitai files can only be added with a Civitai key.{' '}
        <button
          type="button"
          onClick={onAdd}
          className="font-medium text-foreground underline-offset-4 hover:underline"
        >
          Add a key
        </button>
      </p>
      <Button
        variant="ghost"
        size="icon-sm"
        aria-label="Hide this hint"
        className="-my-1.5 ml-auto"
        onClick={dismiss}
      >
        <XIcon />
      </Button>
    </div>
  );
}

/** Imports under way or just failed: what each is doing. */
function Imports({imports}: {imports: LibraryImport[]}) {
  if (!imports.length) return null;
  return (
    <section aria-label="Adding">
      <SectionLabel>Adding</SectionLabel>
      <ul className="divide-y border-y">
        {imports.map(found => {
          const failed = found.status === 'failed';
          const {value, words} = importProgress(found);
          return (
            <li key={found.id} className="space-y-2 py-3.5 motion-enter">
              <div className="flex items-center justify-between gap-4">
                <span className="truncate font-medium">{found.name}</span>
                <span className="shrink-0 text-caption text-muted-foreground tabular-nums">
                  {failed ? 'Not added' : words}
                </span>
              </div>
              {failed ? (
                <p className="flex gap-2 text-caption text-destructive">
                  <CircleAlertIcon className="mt-0.5 size-3.5 shrink-0" />
                  {found.error?.detail}
                </p>
              ) : (
                <Progress value={value} label={`Adding ${found.name}`} />
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

/**
 * What the source said a checkpoint was trained on, when its layers say
 * another family: Bloom went by the layers.
 */
function disagrees(entry: LibraryEntry): boolean {
  const said = entry.trained_on?.toLowerCase() ?? '';
  return (
    entry.kind === 'checkpoint' &&
    said !== '' &&
    !said.includes(entry.family_name.toLowerCase()) &&
    // Pony, Illustrious and NoobAI are SDXL by name only.
    !(entry.family === 'sdxl' && /pony|illustrious|noobai/.test(said))
  );
}

function EntryRow({entry}: {entry: LibraryEntry}) {
  const manage = useCan('models:manage');
  const remove = useDeleteLora();
  const confirm = useConfirm();
  const source = entry.origin.source;
  const checkpoint = entry.kind === 'checkpoint';

  async function ask() {
    const sure = await confirm({
      title: `Delete ${entry.name}?`,
      message: checkpoint
        ? `Frees ${formatBytes(entry.bytes)}. It leaves the models jobs can be assigned to.`
        : `Frees ${formatBytes(entry.bytes)}. Pictures that name it will be refused until it is added again.`,
      confirmLabel: 'Delete',
      destructive: true,
    });
    if (!sure) return;
    // Awaited, not a callback: the row is gone before the list refetches.
    try {
      await remove.mutateAsync(entry.id);
      toast.success(`${entry.name} deleted`);
    } catch {
      // The toast the app shows for a failed action says why.
    }
  }

  return (
    <li className="flex items-center gap-4 py-3.5 motion-enter">
      <Art
        seed={entry.id}
        className="size-10 shrink-0 rounded-(--radius-item)"
      />
      <div className="min-w-0 flex-1 space-y-1">
        <p className="flex items-center gap-2">
          <span className="truncate font-medium">{entry.name}</span>
          {checkpoint && <Badge variant="secondary">Checkpoint</Badge>}
          {entry.in_use && (
            <Badge variant="outline" className="max-sm:hidden">
              In use
            </Badge>
          )}
        </p>
        <p className="flex min-w-0 items-center gap-1.5 text-caption text-muted-foreground">
          <BrandLogo
            name={source === 'hf' ? 'huggingface' : source}
            size={20}
          />
          <span className="truncate">
            {[SOURCES[source], entry.creator, facts(entry)]
              .filter(Boolean)
              .join(' · ')}
            <Advanced>
              {!checkpoint && entry.covers && (
                <span>
                  {' '}
                  · changes the{' '}
                  {entry.covers
                    .map(part => (part === 'model' ? 'model' : 'text encoder'))
                    .join(' and ')}
                </span>
              )}
            </Advanced>
          </span>
        </p>
        <TriggerWords words={entry.trained_words} />
        {disagrees(entry) && (
          <p className="text-caption text-muted-foreground">
            Its page says {entry.trained_on}; its layers are {entry.family_name}
            ’s, which Bloom draws it as.
          </p>
        )}
      </div>
      {manage && (
        <Tooltip label="Delete">
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={`Delete ${entry.name}`}
            disabled={remove.isPending}
            onClick={() => void ask()}
            className="text-muted-foreground hover:text-destructive"
          >
            <Trash2Icon />
          </Button>
        </Tooltip>
      )}
    </li>
  );
}

/** The LoRAs and checkpoints in the library, and those on their way. */
function Added({imports}: {imports: LibraryImport[]}) {
  const entries = useLibraryEntries();
  return (
    <div className="space-y-8">
      <Imports imports={imports} />
      {entries.isPending ? (
        <SkeletonRows count={3} />
      ) : entries.isError ? (
        <ErrorState
          error={entries.error}
          onRetry={() => void entries.refetch()}
        />
      ) : entries.data.length === 0 ? (
        <EmptyState
          icon={<LibraryBigIcon />}
          title="Nothing added yet"
          description="Find a LoRA or a checkpoint. Once it is added, pictures can use it."
        />
      ) : (
        <section aria-label="In your library">
          <SectionLabel>In your library · {entries.data.length}</SectionLabel>
          <ul className="divide-y border-y">
            {entries.data.map(entry => (
              <EntryRow key={entry.id} entry={entry} />
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

/** A compact select beside the search, as Activity's filters are. */
function FilterSelect<T extends string>({
  label,
  value,
  options,
  onChange,
  className,
}: {
  label: string;
  value: T;
  options: Array<[T, string]>;
  onChange: (value: T) => void;
  className?: string;
}) {
  return (
    <Select value={value} onValueChange={next => onChange(next as T)}>
      <SelectTrigger
        aria-label={label}
        className={cn('h-9 w-auto shrink-0 rounded-full', className)}
      >
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {options.map(([option, words]) => (
          <SelectItem key={option} value={option}>
            {words}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** A filter typed in the Filters panel, with what it takes. */
function TextFilter({
  id,
  label,
  hint,
  value,
  drop,
  onChange,
}: {
  id: string;
  label: string;
  hint: string;
  value: string;
  drop: RegExp;
  onChange: (value: string) => void;
}) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-sm font-medium">
        {label}
      </label>
      <Input
        id={id}
        value={value}
        maxLength={64}
        autoComplete="off"
        aria-describedby={`${id}-hint`}
        onChange={event => onChange(event.target.value.replace(drop, ''))}
      />
      <p id={`${id}-hint`} className="text-caption text-muted-foreground">
        {hint}
      </p>
    </div>
  );
}

/** How each rating is named. */
const LEVEL_NAMES: Record<Level, string> = {
  pg13: 'PG-13',
  r: 'R',
  x: 'X',
  xxx: 'XXX',
};

/**
 * Ratings to narrow a Civitai search to, as boxes for those the admin's
 * ceiling allows: those above it are not offered. One always stays ticked.
 */
function RatingFilter({
  allowed,
  chosen,
  onChange,
}: {
  allowed: Level[];
  chosen: Level[];
  onChange: (rating: Level[]) => void;
}) {
  return (
    <fieldset className="space-y-2">
      <legend className="mb-2 text-sm font-medium">Rating</legend>
      <div className="flex flex-wrap gap-x-5 gap-y-2">
        {allowed.map(level => {
          const on = chosen.includes(level);
          const last = on && chosen.length === 1;
          return (
            <label
              key={level}
              className="flex items-center gap-2 text-sm has-disabled:text-muted-foreground"
            >
              <Checkbox
                checked={on}
                disabled={last}
                onCheckedChange={next =>
                  onChange(
                    allowed.filter(each =>
                      each === level ? next === true : chosen.includes(each),
                    ),
                  )
                }
              />
              {LEVEL_NAMES[level]}
            </label>
          );
        })}
      </div>
      <p className="text-caption text-muted-foreground">
        PG-13 includes PG; what Civitai hasn’t rated counts as R. One stays
        ticked.
      </p>
    </fieldset>
  );
}

/**
 * The families Bloom does not take this kind for yet, and why, behind an
 * "i" at the end of the family chips; nothing when it takes every family.
 */
function FamiliesHint({
  kind,
  families,
}: {
  kind: Kind;
  families: Array<{
    id: string;
    name: string;
    why_not?: string | null;
    why_no_checkpoints?: string | null;
  }>;
}) {
  if (families.length === 0) return null;
  return (
    <InfoHint about="families">
      <p className="mb-2">
        {kind === 'checkpoint'
          ? 'Bloom adds checkpoints that hold the whole model in one file: its text encoders and VAE too. Not yet for:'
          : 'Not yet for:'}
      </p>
      <ul className="space-y-1.5">
        {families.map(each => {
          const why =
            kind === 'checkpoint' ? each.why_no_checkpoints : each.why_not;
          return (
            <li key={each.id}>
              <span className="font-medium text-foreground">{each.name}</span>
              {why && <span className="text-muted-foreground"> · {why}</span>}
            </li>
          );
        })}
      </ul>
    </InfoHint>
  );
}

/**
 * The search as the address keeps it, so it can be shared and outlives a
 * reload: `kind`, `source`, `q`, `family`, `sort`, `period`, `tag`,
 * `creator`, `type` and `rating`, read as `readFind` says, within the
 * admin's `ceiling`.
 */
function useFindParams(ceiling: Level | undefined) {
  const [params, setParams] = useSearchParams();
  const read = readFind(params, useAdvanced(), ceiling);
  function set(change: Record<string, string | undefined>) {
    setParams(
      previous => {
        const next = new URLSearchParams(previous);
        for (const [name, value] of Object.entries(change)) {
          if (value) next.set(name, value);
          else next.delete(name);
        }
        return next;
      },
      {replace: true},
    );
  }
  return [read, set] as const;
}

// What "Clear filters" unsets: all but the source and the words.
const CLEARED = {
  family: undefined,
  sort: undefined,
  period: undefined,
  tag: undefined,
  creator: undefined,
  type: undefined,
  rating: undefined,
};

/**
 * LoRAs and checkpoints to find on Civitai and Hugging Face, and the
 * library they are added to. Checkpoints are on Civitai only: Hugging Face
 * marks no file as a single-file checkpoint. Anyone who sees models may
 * look; adding takes `models:manage`.
 */
export function FindTab() {
  const manage = useCan('models:manage');
  const settings = useLibrarySettings().data;
  const imports = useLibraryImports().data ?? [];
  const entries = useLibraryEntries().data;
  const ceiling = settings?.max_level ?? undefined;
  const [asked, set] = useFindParams(ceiling);
  const {kind, source, family} = asked;
  const noun = NOUNS[kind];
  const checkpoints = kind === 'checkpoint';
  // Typed here, and in the address once typing pauses.
  const [query, setQuery] = useState(asked.q ?? '');
  const [tag, setTag] = useState(asked.tag ?? '');
  const [creator, setCreator] = useState(asked.creator ?? '');
  const q = useDebounced(query.trim(), SEARCH_DELAY_MS);
  // A tag starts with a letter or digit: what comes before is dropped.
  const typedTag = useDebounced(
    tag.replace(/^[ .-]+/, '').trim(),
    SEARCH_DELAY_MS,
  );
  const typedCreator = useDebounced(creator.trim(), SEARCH_DELAY_MS);
  // What typing last put in the address, to tell it from a change made
  // elsewhere (back, a link) that the fields then follow.
  const written = useRef({q: asked.q, tag: asked.tag, creator: asked.creator});
  const [showAdded, setShowAdded] = useState(false);
  const [open, setOpen] = useState<LibraryCard>();
  const [editing, setEditing] = useState(false);
  const families = settings?.families ?? [];
  const takes = (each: (typeof families)[number]) =>
    checkpoints ? !!each.checkpoints : each.loras;
  const usable = families.filter(takes);
  const unusable = families.filter(each => !takes(each));
  const civitai = source === 'civitai';
  const allowed = ceiling ? levelsUpTo(ceiling) : [];
  // One rating alone would be nothing to choose.
  const rates = civitai && allowed.length > 1;
  // Hugging Face lists no checkpoint Bloom could tell is one.
  const unsearchable = checkpoints && !civitai;
  // Running ones, and failures not since tried again: the list is newest
  // first, so a version's first import is its latest.
  const pending = imports.filter(
    found =>
      found.status === 'running' ||
      (found.status === 'failed' &&
        importOf(imports, {source: found.source, id: found.version}) === found),
  );
  const running = pending.filter(found => found.status === 'running').length;

  useEffect(() => {
    const typed = {
      q: q || undefined,
      tag: typedTag || undefined,
      creator: typedCreator || undefined,
    };
    written.current = typed;
    set(typed);
    // Not on `set`: it changes with the address, which this sets.
  }, [q, typedTag, typedCreator]);

  useEffect(() => {
    if (asked.q !== written.current.q) setQuery(asked.q ?? '');
    if (asked.tag !== written.current.tag) setTag(asked.tag ?? '');
    if (asked.creator !== written.current.creator) {
      setCreator(asked.creator ?? '');
    }
    written.current = {q: asked.q, tag: asked.tag, creator: asked.creator};
  }, [asked.q, asked.tag, asked.creator]);

  const filters: LibraryFilters = {
    // Left out for LoRAs, as the model manager's default.
    kind: checkpoints ? kind : undefined,
    source,
    q: asked.q,
    family,
    sort: asked.sort,
    period: asked.period,
    tag: asked.tag,
    creator: asked.creator,
    lora_type: asked.type,
    rating: asked.rating,
  };
  const narrowed = [asked.tag, asked.creator, asked.type, asked.rating].filter(
    Boolean,
  ).length;
  const filtered = narrowed > 0 || !!family || !!asked.sort || !!asked.period;

  function change(next: Record<string, string | undefined>) {
    set(next);
    setShowAdded(false);
  }

  function clear(words: boolean) {
    setTag('');
    setCreator('');
    if (words) setQuery('');
    change({...CLEARED, ...(words ? {q: undefined} : {})});
  }

  const toggles = (
    <>
      <Chip pressed={showAdded} onClick={() => setShowAdded(value => !value)}>
        {showAdded ? <CheckIcon /> : <LibraryBigIcon />}
        <span className="max-sm:sr-only">Added</span>
        {entries && (
          <span className="text-muted-foreground tabular-nums">
            {entries.length}
          </span>
        )}
      </Chip>
      {manage && (
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Library settings"
          onClick={() => setEditing(true)}
        >
          <SettingsIcon />
        </Button>
      )}
    </>
  );

  return (
    <>
      <div className="mb-6 space-y-3">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <div className="relative w-full sm:w-70">
            <SearchIcon className="pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              type="search"
              aria-label={`Search ${noun}`}
              placeholder={`Search ${noun}`}
              maxLength={100}
              value={query}
              onChange={event => {
                setQuery(event.target.value);
                setShowAdded(false);
              }}
              className="rounded-full pl-10"
            />
          </div>
          {/* On a phone the toggles share the kind's row, leaving the
              families a row of their own. */}
          <div className="flex items-center gap-1.5 sm:contents">
            <Segmented
              aria-label="Kind"
              options={KIND_OPTIONS}
              value={kind}
              // Another kind has its own families and filters.
              onChange={next =>
                change({
                  kind: next === 'checkpoint' ? next : undefined,
                  family: undefined,
                  type: undefined,
                })
              }
              className="max-sm:min-w-0 max-sm:flex-1"
            />
            <div className="ml-auto flex shrink-0 items-center gap-1.5 sm:order-last">
              {toggles}
            </div>
          </div>
          <Segmented
            aria-label="Source"
            options={SOURCE_OPTIONS}
            value={source}
            onChange={next =>
              change({source: next === 'hf' ? next : undefined})
            }
          />
        </div>
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          {/* Nothing to order or narrow where there is nothing to search. */}
          {!unsearchable && (
            // Never wrapped: the chips beside it give way instead.
            <div className="flex shrink-0 items-center gap-1.5">
              <FilterSelect
                label="Sort"
                value={asked.sort ?? 'downloads'}
                options={SORTS_OF[source].map(sort => [sort, SORTS[sort]])}
                onChange={sort =>
                  change({sort: sort === 'downloads' ? undefined : sort})
                }
                className="max-sm:flex-1"
              />
              {civitai && (
                <FilterSelect
                  label="Period"
                  value={asked.period ?? 'all'}
                  options={Object.entries(PERIODS) as Array<[Period, string]>}
                  onChange={period =>
                    change({period: period === 'all' ? undefined : period})
                  }
                />
              )}
              <Popover>
                <Tooltip label="Filters">
                  <PopoverTrigger asChild>
                    <Button
                      variant="ghost"
                      size={narrowed ? 'sm' : 'icon-sm'}
                      aria-label={
                        narrowed ? `Filters, ${narrowed} set` : 'Filters'
                      }
                      className="shrink-0"
                    >
                      <ListFilterIcon />
                      {narrowed > 0 && (
                        <span className="tabular-nums">{narrowed}</span>
                      )}
                    </Button>
                  </PopoverTrigger>
                </Tooltip>
                <PopoverContent align="start" className="w-80 space-y-5">
                  <TextFilter
                    id="find-tag"
                    label="Tag"
                    hint={`Only ${noun} ${SOURCES[source]} tags so, such as “style”.`}
                    value={tag}
                    drop={TAG}
                    onChange={setTag}
                  />
                  <TextFilter
                    id="find-creator"
                    label="Creator"
                    hint={
                      civitai
                        ? `Only ${noun} by this Civitai username.`
                        : `Only ${noun} by this Hugging Face account or organisation.`
                    }
                    value={creator}
                    drop={ACCOUNT}
                    onChange={setCreator}
                  />
                  {civitai && !checkpoints && (
                    <Advanced>
                      <div className="space-y-1.5">
                        <span
                          id="find-type"
                          className="block text-sm font-medium"
                        >
                          Kind of LoRA
                        </span>
                        <Segmented
                          aria-labelledby="find-type"
                          options={TYPES}
                          value={asked.type ?? 'any'}
                          onChange={type =>
                            change({type: type === 'any' ? undefined : type})
                          }
                          className="sm:w-full"
                        />
                      </div>
                    </Advanced>
                  )}
                  {rates && (
                    <RatingFilter
                      allowed={allowed}
                      chosen={asked.rating ?? allowed}
                      onChange={rating =>
                        change({
                          rating:
                            rating.length < allowed.length
                              ? rating.join(',')
                              : undefined,
                        })
                      }
                    />
                  )}
                </PopoverContent>
              </Popover>
              {filtered && (
                // On a phone an icon, so the filters stay on one row.
                <Button
                  variant="ghost"
                  size="sm"
                  aria-label="Clear filters"
                  className="shrink-0 max-sm:size-8 max-sm:px-0"
                  onClick={() => clear(false)}
                >
                  <XIcon className="sm:hidden" />
                  <span className="max-sm:hidden">Clear filters</span>
                </Button>
              )}
            </div>
          )}
          <div
            className={cn(
              'flex min-w-0 flex-1 items-center gap-1.5',
              !unsearchable && 'sm:border-l sm:pl-3',
            )}
          >
            {!unsearchable && (
              // However many families, one row that scrolls inside the
              // page, fading at its ends; the chips are buttons, so the
              // keyboard reaches each and scrolls it into view.
              <div
                role="toolbar"
                aria-label={`Filter ${noun}`}
                className="-my-1.5 flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto px-1 py-1.5 [mask-image:linear-gradient(to_right,transparent,black_0.5rem,black_calc(100%-1.5rem),transparent)] pr-6 [scrollbar-width:none]"
              >
                <Chip
                  pressed={!family}
                  onClick={() => change({family: undefined})}
                >
                  All
                </Chip>
                {usable.map(each => (
                  <Chip
                    key={each.id}
                    pressed={family === each.id}
                    onClick={() => change({family: each.id})}
                    className="pl-1.5 [&_[data-mark]_svg]:size-full"
                  >
                    <ModelMark
                      model={{logo: each.logo, name: each.name}}
                      size={20}
                    />
                    {each.name}
                  </Chip>
                ))}
              </div>
            )}
            {!unsearchable && <FamiliesHint kind={kind} families={unusable} />}
          </div>
        </div>
      </div>
      {showAdded ? (
        <Added imports={pending} />
      ) : (
        <div className="space-y-8">
          {running > 0 && <Imports imports={pending} />}
          {civitai && manage && settings && !settings.civitai_key && (
            <KeyHint onAdd={() => setEditing(true)} />
          )}
          {unsearchable ? (
            <EmptyState
              icon={<SearchXIcon />}
              title="Checkpoints are found on Civitai"
              description="Hugging Face doesn’t mark which files hold a whole checkpoint, so Bloom can’t tell one from a VAE or a LoRA there. Search Civitai instead."
              action={
                <Button
                  variant="secondary"
                  onClick={() => change({source: undefined})}
                >
                  Search Civitai
                </Button>
              }
            />
          ) : (
            // Not before the settings: a link's ratings are read within
            // their ceiling, and the search would be asked twice.
            settings && (
              <Results
                filters={filters}
                onOpen={setOpen}
                onClear={filtered || asked.q ? () => clear(true) : undefined}
              />
            )
          )}
        </div>
      )}
      <LoraSheet
        card={open}
        onClose={() => setOpen(undefined)}
        onSettings={() => {
          setOpen(undefined);
          setEditing(true);
        }}
      />
      {manage && <LoraSettings open={editing} onOpenChange={setEditing} />}
    </>
  );
}
