/**
 * Images' page: a prompt at the top, the pictures below, newest first. A
 * picture opens large at the route `/g/<id>`.
 */

import {Art, Button, Spinner} from '@bloom/ui';
import {useApi, useBloom, useRoute} from '@bloom/ui/react';
import {ArrowUpIcon} from 'lucide-react';
import {useCallback, useEffect, useRef, useState} from 'react';

import {
  createGeneration,
  deleteGeneration,
  type Generation,
  listGenerations,
} from './api';
import {client} from './api/client.gen';
import {
  type Aspect,
  ASPECTS,
  DevelopingTile,
  FailedTile,
  type PictureActions,
  PictureTile,
  Viewer,
} from './picture';
import {explain} from './problems';

/** A small outline of a shape, drawn in its chip. */
function ShapeMark({aspect}: {aspect: Aspect}) {
  const {ratio} = ASPECTS[aspect];
  const [width, height] = ratio >= 1 ? [14, 14 / ratio] : [14 * ratio, 14];
  return (
    <span className="flex size-3.5 items-center justify-center" aria-hidden>
      <span
        className="rounded-[2px] border-[1.5px] border-current"
        style={{width, height}}
      />
    </span>
  );
}

const SHAPES = Object.keys(ASPECTS) as Aspect[];

interface Draft {
  prompt: string;
  aspect: Aspect;
}

function Composer({
  draft,
  onChange,
  onSubmit,
  sending,
}: {
  draft: Draft;
  onChange: (draft: Draft) => void;
  onSubmit: () => void;
  sending: boolean;
}) {
  const prompt = useRef<HTMLTextAreaElement>(null);
  const ready = draft.prompt.trim().length > 0 && !sending;

  // Grows with what is written, up to a few lines.
  useEffect(() => {
    const box = prompt.current;
    if (!box) return;
    box.style.height = 'auto';
    box.style.height = `${Math.min(box.scrollHeight, 200)}px`;
  }, [draft.prompt]);

  return (
    <form
      onSubmit={event => {
        event.preventDefault();
        if (ready) onSubmit();
      }}
      className="rounded-(--radius-card) border bg-card shadow-(--shadow-raised) transition-[border-color] duration-(--duration-fast) focus-within:border-input"
    >
      <label htmlFor="prompt" className="sr-only">
        Describe a picture
      </label>
      <textarea
        id="prompt"
        ref={prompt}
        rows={2}
        value={draft.prompt}
        maxLength={2000}
        placeholder="Describe a picture: a subject, a place, a style, the light…"
        onChange={event => onChange({...draft, prompt: event.target.value})}
        onKeyDown={event => {
          // Enter mid-composition picks a character in an IME; it does not
          // send.
          if (event.nativeEvent.isComposing) return;
          if (event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault();
            if (ready) onSubmit();
          }
        }}
        className="block w-full resize-none bg-transparent px-5 pt-5 pb-2 text-base leading-relaxed placeholder:text-muted-foreground focus:outline-none"
      />
      <div className="flex flex-wrap items-center gap-2 px-3 pt-1 pb-3">
        <div
          role="radiogroup"
          aria-label="Shape"
          className="flex flex-wrap gap-1"
          onKeyDown={event => {
            // One tab stop; the arrows move the choice, as radios do.
            const step = {
              ArrowRight: 1,
              ArrowDown: 1,
              ArrowLeft: -1,
              ArrowUp: -1,
            }[event.key];
            if (!step) return;
            event.preventDefault();
            const index = SHAPES.indexOf(draft.aspect);
            const aspect =
              SHAPES[(index + step + SHAPES.length) % SHAPES.length];
            onChange({...draft, aspect});
            event.currentTarget
              .querySelector<HTMLElement>(`[data-aspect="${aspect}"]`)
              ?.focus();
          }}
        >
          {SHAPES.map(aspect => (
            <button
              key={aspect}
              type="button"
              role="radio"
              data-aspect={aspect}
              aria-checked={draft.aspect === aspect}
              tabIndex={draft.aspect === aspect ? 0 : -1}
              onClick={() => onChange({...draft, aspect})}
              className="flex h-8 items-center gap-1.5 rounded-full px-3 text-caption max-sm:px-2.5 text-muted-foreground transition-colors duration-(--duration-fast) hover:bg-accent hover:text-foreground aria-checked:bg-secondary aria-checked:text-foreground"
            >
              <ShapeMark aspect={aspect} />
              {ASPECTS[aspect].label}
            </button>
          ))}
        </div>
        <Button
          type="submit"
          disabled={!ready}
          className="ml-auto"
          aria-label="Generate"
        >
          {sending ? <Spinner /> : <ArrowUpIcon />}
          <span className="max-sm:hidden">Generate</span>
        </Button>
      </div>
    </form>
  );
}

function EmptyGallery() {
  return (
    <Art
      scene="images"
      className="flex min-h-72 flex-col justify-end rounded-(--radius-card) p-(--space-card) text-(--on-art) md:min-h-96 md:p-10"
    >
      <h2 className="text-xl font-medium md:text-2xl">Nothing developed yet</h2>
      <p className="mt-2 max-w-md text-balance opacity-80">
        Describe a picture above. It is made here, on this machine, and only you
        see it.
      </p>
    </Art>
  );
}

/** Columns for a gallery this wide, in pixels. */
function columnsFor(width: number): number {
  return width < 640 ? 2 : width < 1024 ? 3 : 4;
}

/**
 * Pictures in columns, each kept whole and in its shape. Each goes to the
 * shortest column so far, so the newest fill the top row, left to right.
 */
function Gallery({
  generations,
  actions,
}: {
  generations: Generation[];
  actions: PictureActions;
}) {
  const box = useRef<HTMLElement>(null);
  const [count, setCount] = useState(3);
  useEffect(() => {
    const element = box.current;
    if (!element) return;
    const observer = new ResizeObserver(([entry]) =>
      setCount(columnsFor(entry.contentRect.width)),
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const columns: Generation[][] = Array.from({length: count}, () => []);
  const heights = new Array<number>(count).fill(0);
  for (const generation of generations) {
    const shortest = heights.indexOf(Math.min(...heights));
    columns[shortest].push(generation);
    heights[shortest] += 1 / ASPECTS[generation.aspect].ratio;
  }

  return (
    <section ref={box} aria-label="Your pictures" className="flex gap-3">
      {columns.map((column, index) => (
        <div key={index} className="flex min-w-0 flex-1 flex-col gap-3">
          {column.map(generation =>
            generation.status === 'ready' ? (
              <PictureTile
                key={generation.id}
                generation={generation}
                actions={actions}
              />
            ) : generation.status === 'generating' ? (
              <DevelopingTile key={generation.id} generation={generation} />
            ) : (
              <FailedTile
                key={generation.id}
                generation={generation}
                actions={actions}
              />
            ),
          )}
        </div>
      ))}
    </section>
  );
}

function pictureOf(route: string): string | undefined {
  return /^\/g\/(\w+)$/.exec(route)?.[1];
}

export function App() {
  const bloom = useBloom();
  useApi(client);
  const current = pictureOf(useRoute());
  const [generations, setGenerations] = useState<Generation[]>();
  const [draft, setDraft] = useState<Draft>({
    prompt: '',
    aspect: 'square',
  });
  const [sending, setSending] = useState(false);

  const refresh = useCallback(() => listGenerations().then(setGenerations), []);

  useEffect(() => {
    refresh().catch(() => {
      setGenerations([]);
      bloom.toast('Could not load your pictures.', 'error');
    });
  }, [bloom, refresh]);

  // Follow pictures while they develop.
  const developing = generations?.some(g => g.status === 'generating') ?? false;
  useEffect(() => {
    if (!developing) return;
    const timer = setInterval(() => void refresh().catch(() => {}), 700);
    return () => clearInterval(timer);
  }, [developing, refresh]);

  const open = generations?.find(g => g.id === current);
  useEffect(() => {
    if (generations && current && !open) bloom.navigate('/', {replace: true});
    bloom.setTitle(open ? open.prompt : '');
  }, [bloom, generations, current, open]);

  async function generate() {
    setSending(true);
    try {
      const created = await createGeneration({
        generationIn: {
          prompt: draft.prompt.trim(),
          aspect: draft.aspect,
        },
      });
      setGenerations(list => [created, ...(list ?? [])]);
    } catch (error) {
      bloom.toast(explain(error as {code?: string}).join(' '), 'error');
    } finally {
      setSending(false);
    }
  }

  const actions: PictureActions = {
    onOpen: generation => bloom.navigate(`/g/${generation.id}`),
    onReuse: generation => {
      // The prompt and shape again; a fresh seed makes it a new picture.
      setDraft({prompt: generation.prompt, aspect: generation.aspect});
      if (current) bloom.navigate('/');
      window.scrollTo({top: 0, behavior: 'smooth'});
    },
    onDelete: async generation => {
      if (
        generation.status === 'ready' &&
        !(await bloom.confirm({
          title: 'Delete this picture?',
          message: 'It is removed from your pictures for good.',
          confirmLabel: 'Delete',
          destructive: true,
        }))
      ) {
        return;
      }
      try {
        await deleteGeneration({generation_id: generation.id});
        setGenerations(list => list?.filter(g => g.id !== generation.id));
        if (current === generation.id) bloom.navigate('/', {replace: true});
      } catch {
        bloom.toast('Could not delete the picture. Try again.', 'error');
      }
    },
  };

  if (!generations) return null;
  return (
    <main className="mx-auto flex w-full max-w-6xl flex-col gap-8 p-4 sm:p-(--space-page)">
      <Composer
        draft={draft}
        onChange={setDraft}
        onSubmit={() => void generate()}
        sending={sending}
      />
      {generations.length === 0 ? (
        <EmptyGallery />
      ) : (
        <Gallery generations={generations} actions={actions} />
      )}
      <Viewer
        generation={open}
        actions={actions}
        onClose={() => bloom.navigate('/')}
      />
    </main>
  );
}
