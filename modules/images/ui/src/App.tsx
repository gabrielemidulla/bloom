/**
 * Images' page: the pictures, newest first, under a composer docked at the
 * bottom. A picture opens large at the route `/g/<id>`.
 */

import {
  Advanced,
  Art,
  LeavesMachine,
  Popover,
  PopoverAnchor,
  useAdvanced,
} from '@bloom/ui';
import {BloomBridgeError} from '@bloom/ui/bridge';
import {Composer, ComposerDock, ModelChip, usePhoneWidth} from '@bloom/ui/chat';
import type {SlotModels} from '@bloom/ui/protocol';
import {useApi, useBloom, useRoute} from '@bloom/ui/react';
import {useCallback, useEffect, useRef, useState} from 'react';

import {
  createGeneration,
  createInput,
  deleteGeneration,
  type Generation,
  getPainter,
  listGenerations,
  type Painter,
} from './api';
import {client} from './api/client.gen';
import {type Draft, draftOf, EMPTY, fitNote, fitTo, requestOf} from './draft';
import {
  ASPECTS,
  DevelopingTile,
  FailedTile,
  type PictureActions,
  PictureTile,
  Viewer,
} from './picture';
import {explain} from './problems';
import {
  AddPicture,
  CountChip,
  FitNotice,
  GivenPicture,
  Parameters,
  ParametersPanel,
  ShapeChip,
  type Use,
} from './tools';

const SLOT = 'painter';

/** The first view; `elsewhere` names the provider that draws, if remote. */
function EmptyGallery({elsewhere}: {elsewhere?: string}) {
  return (
    <Art
      scene="images"
      className="flex min-h-72 flex-col justify-end rounded-(--radius-card) p-(--space-card) text-(--on-art) md:min-h-96 md:p-10"
    >
      <h2 className="text-xl font-medium md:text-2xl">What should we make?</h2>
      <p className="mt-2 max-w-md text-balance opacity-80">
        Describe a picture below.{' '}
        {elsewhere
          ? `It is drawn by ${elsewhere}, and only you see it here.`
          : 'It is made here, on this machine, and only you see it.'}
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

/** A file the person picked, as a data URL. */
function dataUrlOf(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

export function App() {
  const bloom = useBloom();
  useApi(client);
  const advanced = useAdvanced();
  const phone = usePhoneWidth(document.documentElement);
  const current = pictureOf(useRoute());
  const [generations, setGenerations] = useState<Generation[]>();
  const [draft, setDraft] = useState<Draft>(EMPTY);
  // The draft as it is now, for what finishes after an await: a model
  // change must not undo what was typed while the change was saved.
  const latest = useRef(draft);
  useEffect(() => {
    latest.current = draft;
  });
  const [sending, setSending] = useState(false);
  // What the painter's model takes, and who may change it: Advanced only,
  // so they are asked for only there.
  const [painter, setPainter] = useState<Painter | null>(null);
  const [models, setModels] = useState<SlotModels>();
  // What a model did to the draft, said until the draft changes again.
  const [fit, setFit] = useState<{note: string; draft: Draft} | null>(null);
  const fitShown = fit?.draft === draft ? fit.note : null;

  const refresh = useCallback(() => listGenerations().then(setGenerations), []);

  useEffect(() => {
    refresh().catch(() => {
      setGenerations([]);
      bloom.toast('Could not load your pictures.', 'error');
    });
  }, [bloom, refresh]);

  // Simple needs the slot's model too: to say when pictures leave this
  // machine.
  useEffect(() => {
    bloom.slotModels?.(SLOT).then(setModels, () => setModels(undefined));
  }, [bloom]);

  useEffect(() => {
    if (!advanced) return;
    getPainter().then(setPainter, () => setPainter(null));
  }, [advanced]);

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

  /**
   * A draft as the painter's model takes it, noting what it left out or
   * lowered, and that a recipe was made with another model.
   */
  function fitted(next: Draft, to: Painter | null, madeWith?: string): Draft {
    if (!to) return next;
    const made = fitTo(next, to);
    const note = fitNote(made, to, madeWith);
    setFit(note ? {note, draft: made.draft} : null);
    return made.draft;
  }

  /** The name of the model that made a picture, if not the painter's. */
  function otherModel(generation: Generation): string | undefined {
    const {model, variant} = generation.recipe;
    if (!painter || !variant || variant === painter.variant) return undefined;
    const known = [models?.current, ...(models?.choices ?? [])].find(
      choice => choice?.variant === variant,
    );
    return known?.name ?? model ?? undefined;
  }

  async function generate() {
    setFit(null);
    setSending(true);
    const count = advanced ? draft.count : 1;
    try {
      for (let index = 0; index < count; index++) {
        const created = await createGeneration({
          generationIn: requestOf(draft, advanced, index),
        });
        setGenerations(list => [created, ...(list ?? [])]);
      }
    } catch (error) {
      bloom.toast(explain(error as {code?: string}).join(' '), 'error');
    } finally {
      setSending(false);
    }
  }

  async function give(file: Blob, use: Use) {
    try {
      const given = await createInput({
        inputIn: {data: await dataUrlOf(file)},
      });
      setDraft(now =>
        use === 'start'
          ? {...now, init_image: given.id}
          : {...now, ref_images: [...now.ref_images, given.id]},
      );
    } catch (error) {
      bloom.toast(explain(error as {code?: string}).join(' '), 'error');
    }
  }

  async function changeModel(variant: string) {
    try {
      setModels(await bloom.setSlotModel?.(SLOT, variant));
      const next = await getPainter();
      setPainter(next);
      setDraft(fitted(latest.current, next));
    } catch (error) {
      // Kept the model it had: nothing to say.
      if (error instanceof BloomBridgeError && error.code === 'cancelled') {
        return;
      }
      bloom.toast('Could not change the model. Try again.', 'error');
    }
  }

  function backToComposer() {
    if (current) bloom.navigate('/');
  }

  const actions: PictureActions = {
    onOpen: generation => bloom.navigate(`/g/${generation.id}`),
    onReuse: generation => {
      // The prompt and shape again; a fresh seed makes it a new picture.
      setDraft(now => ({
        ...now,
        prompt: generation.prompt,
        aspect: generation.aspect,
      }));
      backToComposer();
    },
    onUseSettings: generation => {
      const draftFor = draftOf(generation.recipe);
      setDraft(fitted(draftFor, painter, otherModel(generation)));
      backToComposer();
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

  // What a model did and the pictures given, above the composer's text:
  // Advanced only.
  const given = (
    <>
      {fitShown && <FitNotice note={fitShown} onDismiss={() => setFit(null)} />}
      {draft.init_image && (
        <GivenPicture
          id={draft.init_image}
          use="start"
          onRemove={() =>
            setDraft(now => ({...now, init_image: null, strength: null}))
          }
        />
      )}
      {draft.ref_images.map(id => (
        <GivenPicture
          key={id}
          id={id}
          use="reference"
          onRemove={() =>
            setDraft(now => ({
              ...now,
              ref_images: now.ref_images.filter(ref => ref !== id),
            }))
          }
        />
      ))}
    </>
  );

  if (!generations) return null;
  return (
    <div className="relative h-dvh bg-background">
      <main className="h-full overflow-y-auto">
        <div className="mx-auto w-full max-w-6xl p-4 pb-64 sm:p-(--space-page) sm:pb-64">
          {generations.length === 0 ? (
            <EmptyGallery elsewhere={models?.current?.remote?.provider} />
          ) : (
            <Gallery generations={generations} actions={actions} />
          )}
        </div>
      </main>
      <ComposerDock phone={phone}>
        <Popover>
          {/* Parameters open over the whole composer, never on its text. */}
          <PopoverAnchor asChild>
            <div>
              <Composer
                value={draft.prompt}
                onValueChange={prompt => setDraft(now => ({...now, prompt}))}
                onSend={() => void generate()}
                placeholder="Describe a picture"
                label="Describe a picture"
                disabled={sending}
                // Consent is never Advanced-only: both modes say it.
                note={
                  models?.current?.remote && (
                    <LeavesMachine
                      provider={models.current.remote.provider}
                      host={models.current.remote.host}
                    />
                  )
                }
                attachments={
                  advanced &&
                  (fitShown || draft.init_image || draft.ref_images.length)
                    ? given
                    : undefined
                }
                tools={
                  <>
                    <Advanced>
                      {painter && (
                        <AddPicture
                          painter={painter}
                          draft={draft}
                          onPick={(file, use) => void give(file, use)}
                        />
                      )}
                      {models && (
                        <ModelChip
                          models={models}
                          compact={phone}
                          onChange={variant => void changeModel(variant)}
                          onManage={() =>
                            bloom.navigate('/models', {host: true})
                          }
                        />
                      )}
                    </Advanced>
                    <ShapeChip
                      aspect={draft.aspect}
                      onChange={aspect => setDraft(now => ({...now, aspect}))}
                    />
                    <Advanced>
                      {painter && (
                        <CountChip
                          count={draft.count}
                          onChange={count => setDraft(now => ({...now, count}))}
                        />
                      )}
                      {painter && <Parameters draft={draft} />}
                    </Advanced>
                  </>
                }
              />
            </div>
          </PopoverAnchor>
          {advanced && painter && (
            <ParametersPanel
              painter={painter}
              draft={draft}
              onChange={setDraft}
            />
          )}
        </Popover>
      </ComposerDock>
      <Viewer
        generation={open}
        actions={actions}
        onClose={() => bloom.navigate('/')}
      />
    </div>
  );
}
