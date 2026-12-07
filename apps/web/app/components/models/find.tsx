import {
  CheckIcon,
  CircleAlertIcon,
  LibraryBigIcon,
  SearchIcon,
  SearchXIcon,
  SettingsIcon,
  Trash2Icon,
} from 'lucide-react';
import {useState} from 'react';
import {toast} from 'sonner';

import {
  Advanced,
  Art,
  Badge,
  Button,
  Chip,
  Input,
  Progress,
  Segmented,
  Skeleton,
  Tooltip,
  useConfirm,
} from '@bloom/ui';
import {EmptyState, ErrorState, SectionLabel} from '@bloom/ui/page';
import {useDebounced} from '~/components/chats';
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
  useCan,
  useDeleteLora,
  useLibraryEntries,
  useLibraryImports,
  useLibrarySearch,
  useLibrarySettings,
} from '~/data/queries';
import type {LibraryCard, LibraryEntry, LibraryImport} from '~/data/types';
import {ApiError} from '~/data/types';
import {formatBytes} from '~/lib/format';

type Source = LibraryCard['source'];

const SOURCE_OPTIONS = (Object.keys(SOURCES) as Source[]).map(value => ({
  value,
  label: SOURCES[value],
}));

// Each search reaches Civitai or Hugging Face: wait for a pause in typing.
const SEARCH_DELAY_MS = 400;

const GRID = 'grid grid-cols-2 gap-x-4 gap-y-6 sm:grid-cols-3 lg:grid-cols-4';

/** Family, size: what a card says under its name. */
const facts = (card: {family_name?: string | null; bytes?: number | null}) =>
  [card.family_name, typeof card.bytes === 'number' && formatBytes(card.bytes)]
    .filter(Boolean)
    .join(' · ');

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

function Results({
  source,
  q,
  family,
  onOpen,
  onClear,
}: {
  source: Source;
  q: string;
  family?: string;
  onOpen: (card: LibraryCard) => void;
  onClear: () => void;
}) {
  const search = useLibrarySearch({source, q, family});
  if (search.isPending) return <GridSkeleton />;
  // A page after the first that fails keeps the ones shown.
  if (search.isError && !search.isFetchNextPageError) {
    return (
      <SearchProblem error={search.error} retry={() => void search.refetch()} />
    );
  }
  const cards = search.data.pages.flatMap(page => page.items);
  if (!cards.length) {
    return (
      <EmptyState
        icon={<SearchXIcon />}
        title="No LoRAs match"
        description={`${SOURCES[source]} has none Bloom can use for this search.`}
        action={
          (q || family) && (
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
      {search.hasNextPage && !search.isFetchNextPageError && (
        <div className="flex justify-center">
          <Button
            variant="secondary"
            disabled={search.isFetchingNextPage}
            onClick={() => void search.fetchNextPage()}
          >
            {search.isFetchingNextPage ? 'Loading' : 'More'}
          </Button>
        </div>
      )}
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

function EntryRow({entry}: {entry: LibraryEntry}) {
  const manage = useCan('models:manage');
  const remove = useDeleteLora();
  const confirm = useConfirm();

  async function ask() {
    const sure = await confirm({
      title: `Delete ${entry.name}?`,
      message: `Frees ${formatBytes(entry.bytes)}. Pictures that name it will be refused until it is added again.`,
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
          {entry.in_use && (
            <Badge variant="outline" className="max-sm:hidden">
              In use
            </Badge>
          )}
        </p>
        <p className="truncate text-caption text-muted-foreground">
          {[entry.creator, facts(entry)].filter(Boolean).join(' · ')}
          <Advanced>
            {entry.covers && (
              <span>
                {' '}
                · changes the{' '}
                {entry.covers
                  .map(part => (part === 'model' ? 'model' : 'text encoder'))
                  .join(' and ')}
              </span>
            )}
          </Advanced>
        </p>
        <TriggerWords words={entry.trained_words} />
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

/** The LoRAs in the library, and those on their way. */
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
          title="No LoRAs yet"
          description="Find one, and once it is added, pictures can use it."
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

/**
 * LoRAs to find on Civitai and Hugging Face, and the library they are
 * added to. Anyone who sees models may look; adding takes `models:manage`.
 */
export function FindTab() {
  const manage = useCan('models:manage');
  const settings = useLibrarySettings().data;
  const imports = useLibraryImports().data ?? [];
  const entries = useLibraryEntries().data;
  const [source, setSource] = useState<Source>('civitai');
  const [query, setQuery] = useState('');
  const q = useDebounced(query.trim(), SEARCH_DELAY_MS);
  const [family, setFamily] = useState<string>();
  const [showAdded, setShowAdded] = useState(false);
  const [open, setOpen] = useState<LibraryCard>();
  const [editing, setEditing] = useState(false);
  const families = settings?.families ?? [];
  const usable = families.filter(each => each.loras);
  const unusable = families.filter(each => !each.loras);
  // Running ones, and failures not since tried again: the list is newest
  // first, so a version's first import is its latest.
  const pending = imports.filter(
    found =>
      found.status === 'running' ||
      (found.status === 'failed' &&
        importOf(imports, {source: found.source, id: found.version}) === found),
  );
  const running = pending.filter(found => found.status === 'running').length;

  const toggles = (
    <>
      <Chip pressed={showAdded} onClick={() => setShowAdded(value => !value)}>
        {showAdded ? <CheckIcon /> : <LibraryBigIcon />}
        Added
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
              aria-label="Search LoRAs"
              placeholder="Search LoRAs"
              value={query}
              onChange={event => {
                setQuery(event.target.value);
                setShowAdded(false);
              }}
              className="rounded-full pl-10"
            />
          </div>
          <Segmented
            aria-label="Source"
            options={SOURCE_OPTIONS}
            value={source}
            onChange={next => {
              setSource(next);
              setShowAdded(false);
            }}
          />
          <div className="ml-auto flex items-center gap-1.5 max-sm:hidden">
            {toggles}
          </div>
        </div>
        <div
          role="toolbar"
          aria-label="Filter LoRAs"
          className="flex items-center gap-1.5 max-sm:-mx-(--space-page) max-sm:-my-1.5 max-sm:overflow-x-auto max-sm:px-(--space-page) max-sm:py-1.5 max-sm:[mask-image:linear-gradient(to_right,transparent,black_1rem,black_calc(100%-1.5rem),transparent)] max-sm:[scrollbar-width:none]"
        >
          <Chip
            pressed={!family}
            onClick={() => {
              setFamily(undefined);
              setShowAdded(false);
            }}
          >
            All
          </Chip>
          {usable.map(each => (
            <Chip
              key={each.id}
              pressed={family === each.id}
              onClick={() => {
                setFamily(each.id);
                setShowAdded(false);
              }}
            >
              {each.name}
            </Chip>
          ))}
          <span className="flex items-center gap-1.5 pl-2 sm:hidden">
            {toggles}
          </span>
        </div>
        {unusable.map(each => (
          <p key={each.id} className="text-caption text-muted-foreground">
            No LoRAs for {each.name} yet. {each.why_not}
          </p>
        ))}
      </div>
      {showAdded ? (
        <Added imports={pending} />
      ) : (
        <div className="space-y-8">
          {running > 0 && <Imports imports={pending} />}
          <Results
            source={source}
            q={q}
            family={family}
            onOpen={setOpen}
            onClear={() => {
              setQuery('');
              setFamily(undefined);
            }}
          />
        </div>
      )}
      <LoraSheet card={open} onClose={() => setOpen(undefined)} />
      {manage && <LoraSettings open={editing} onOpenChange={setEditing} />}
    </>
  );
}
