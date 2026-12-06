/**
 * A picture in the gallery, the tile it shows while it develops, and the
 * large view. Pictures come from the module's backend through
 * `bloom.fetch`, which attaches the token an `<img src>` cannot.
 */

import {
  Advanced,
  Button,
  cn,
  Dialog,
  DialogPanel,
  DialogTitle,
  ModelMark,
  Progress,
  Spinner,
} from '@bloom/ui';
import type {SlotModel} from '@bloom/ui/protocol';
import {useBloom} from '@bloom/ui/react';
import {
  CopyIcon,
  DownloadIcon,
  RotateCcwIcon,
  Trash2Icon,
  TriangleAlertIcon,
  XIcon,
} from 'lucide-react';
import {useEffect, useState} from 'react';

import type {Generation} from './api';
import {explain, MODEL_PROBLEMS} from './problems';

export type Aspect = Generation['aspect'];

/** Each shape: its name and its width over its height. */
export const ASPECTS: Record<Aspect, {label: string; ratio: number}> = {
  square: {label: '1:1', ratio: 1},
  portrait: {label: '3:4', ratio: 3 / 4},
  landscape: {label: '4:3', ratio: 4 / 3},
  wide: {label: '16:9', ratio: 16 / 9},
  tall: {label: '9:16', ratio: 9 / 16},
};

/** What people do with a picture. */
export interface PictureActions {
  onOpen: (generation: Generation) => void;
  onReuse: (generation: Generation) => void;
  onDelete: (generation: Generation) => void;
}

/** An object URL of a file of the module's backend, revoked when unused. */
function useFile(path: string | null): string | undefined {
  const bloom = useBloom();
  const [url, setUrl] = useState<string>();
  useEffect(() => {
    if (!path) return;
    let made: string | undefined;
    let live = true;
    void bloom
      .fetch(path)
      .then(response => (response.ok ? response.blob() : null))
      .then(blob => {
        if (!blob || !live) return;
        made = URL.createObjectURL(blob);
        setUrl(made);
      })
      .catch(() => {});
    return () => {
      live = false;
      if (made) URL.revokeObjectURL(made);
      setUrl(undefined);
    };
  }, [bloom, path]);
  return url;
}

function useCopyPrompt() {
  const bloom = useBloom();
  return async (prompt: string) => {
    try {
      await navigator.clipboard.writeText(prompt);
      bloom.toast('Prompt copied.');
    } catch {
      bloom.toast('Copying is not allowed here.', 'error');
    }
  };
}

function useDownload() {
  const bloom = useBloom();
  return async (generation: Generation) => {
    try {
      const response = await bloom.fetch(`/generations/${generation.id}/image`);
      if (!response.ok) throw new Error(String(response.status));
      const name =
        /filename="?([^";]+)"?/.exec(
          response.headers.get('content-disposition') ?? '',
        )?.[1] ?? `${generation.id}.png`;
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement('a');
      link.href = url;
      link.download = name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      bloom.toast('Could not download the picture. Try again.', 'error');
    }
  };
}

/** A round button over a picture. */
function OverlayButton({
  label,
  onClick,
  children,
  className,
}: {
  label: string;
  onClick: () => void;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      onClick={event => {
        event.stopPropagation();
        onClick();
      }}
      className={cn(
        'flex size-9 items-center justify-center rounded-full bg-background/85 text-foreground shadow-(--shadow-raised) backdrop-blur-md transition-[background-color,transform] duration-(--duration-fast) ease-out hover:bg-background active:scale-95 [&>svg]:size-4',
        className,
      )}
    >
      {children}
    </button>
  );
}

/** A finished picture: hovering shows its prompt and what to do with it. */
export function PictureTile({
  generation,
  actions,
}: {
  generation: Generation;
  actions: PictureActions;
}) {
  const url = useFile(`/generations/${generation.id}/thumbnail`);
  const copy = useCopyPrompt();
  const download = useDownload();
  return (
    <figure
      className="group relative overflow-hidden rounded-(--radius-item) bg-muted motion-enter"
      style={{aspectRatio: `${generation.width} / ${generation.height}`}}
    >
      <button
        type="button"
        onClick={() => actions.onOpen(generation)}
        aria-label={`Open “${generation.prompt}”`}
        className="block size-full cursor-zoom-in focus-visible:outline-none"
      >
        {url && (
          <img
            src={url}
            alt={generation.prompt}
            className="size-full object-cover motion-enter"
          />
        )}
      </button>
      <figcaption className="pointer-events-none absolute inset-x-0 bottom-0 bg-linear-to-t from-(--overlay) to-transparent px-3.5 pt-10 pb-3 text-caption leading-snug text-(--on-art) opacity-0 transition-opacity duration-(--duration-base) ease-out group-focus-within:opacity-100 group-hover:opacity-100 max-md:hidden">
        <span className="line-clamp-2">{generation.prompt}</span>
      </figcaption>
      <div className="absolute top-2.5 right-2.5 flex gap-1.5 opacity-0 transition-opacity duration-(--duration-base) ease-out group-focus-within:opacity-100 group-hover:opacity-100 max-md:hidden">
        <OverlayButton
          label="Download"
          onClick={() => void download(generation)}
        >
          <DownloadIcon />
        </OverlayButton>
        <OverlayButton
          label="Copy prompt"
          onClick={() => void copy(generation.prompt)}
        >
          <CopyIcon />
        </OverlayButton>
        <OverlayButton
          label="Use this prompt"
          onClick={() => actions.onReuse(generation)}
        >
          <RotateCcwIcon />
        </OverlayButton>
        <OverlayButton
          label="Delete"
          onClick={() => actions.onDelete(generation)}
          className="hover:text-destructive"
        >
          <Trash2Icon />
        </OverlayButton>
      </div>
    </figure>
  );
}

/** A picture being drawn: its shape, how far it is, and what it will show. */
export function DevelopingTile({generation}: {generation: Generation}) {
  const percent = Math.round(generation.progress * 100);
  return (
    <figure
      // Its shape, but never too short for what it says.
      className="relative flex min-h-40 flex-col justify-end overflow-hidden rounded-(--radius-item) border bg-card p-4 motion-enter"
      style={{aspectRatio: ASPECTS[generation.aspect].ratio}}
    >
      <div
        aria-hidden
        className="absolute inset-0 animate-pulse bg-muted/70 [animation-duration:2.4s]"
      />
      <div className="relative flex flex-col gap-3">
        <div className="flex items-baseline justify-between gap-3">
          <span className="flex items-center gap-2 text-caption font-medium">
            <Spinner className="size-3.5" />
            {percent ? 'Developing' : 'Starting'}
          </span>
          <Advanced>
            <span className="font-mono text-caption text-muted-foreground tabular-nums">
              {percent}%
            </span>
          </Advanced>
        </div>
        <Progress value={generation.progress} label="Progress" />
        <figcaption className="line-clamp-2 text-caption text-muted-foreground">
          {generation.prompt}
        </figcaption>
      </div>
    </figure>
  );
}

/** A picture that could not be made: why, and what to do next. */
export function FailedTile({
  generation,
  actions,
}: {
  generation: Generation;
  actions: PictureActions;
}) {
  const bloom = useBloom();
  const [title, hint] = explain(generation.error);
  const fixable = generation.error && MODEL_PROBLEMS.has(generation.error.code);
  return (
    <figure
      role="alert"
      className="flex flex-col justify-between gap-4 rounded-(--radius-item) border bg-card p-4 motion-enter"
    >
      <div className="flex flex-col gap-1.5">
        <TriangleAlertIcon className="mb-1 size-4 text-destructive" />
        <p className="font-medium">{title}</p>
        <p className="text-caption text-muted-foreground">{hint}</p>
        <Advanced>
          {generation.error?.code && (
            <p className="font-mono text-xs break-words text-muted-foreground">
              {generation.error.code}
              {typeof generation.error.detail === 'string' &&
                `: ${generation.error.detail}`}
            </p>
          )}
        </Advanced>
      </div>
      <div className="flex flex-wrap gap-2">
        {fixable && bloom.user.role === 'admin' ? (
          <Button
            size="sm"
            onClick={() => bloom.navigate('/models', {host: true})}
          >
            Open Models
          </Button>
        ) : (
          <Button
            size="sm"
            variant="secondary"
            onClick={() => actions.onReuse(generation)}
          >
            Try again
          </Button>
        )}
        <Button
          size="sm"
          variant="ghost"
          onClick={() => actions.onDelete(generation)}
        >
          Dismiss
        </Button>
      </div>
    </figure>
  );
}

function Detail({label, children}: {label: string; children: React.ReactNode}) {
  return (
    <div className="flex items-baseline justify-between gap-4 py-2">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="truncate text-right tabular-nums">{children}</dd>
    </div>
  );
}

/**
 * The painter's models as the host names them, to name what made a
 * picture; none on a host that cannot say.
 */
function usePainterModels(): SlotModel[] {
  const bloom = useBloom();
  const [models, setModels] = useState<SlotModel[]>([]);
  useEffect(() => {
    bloom.slotModels?.('painter').then(
      found =>
        setModels([
          ...(found.current ? [found.current] : []),
          ...found.choices,
        ]),
      () => {},
    );
  }, [bloom]);
  return models;
}

/** The large view: the whole picture, and everything that made it. */
export function Viewer({
  generation,
  actions,
  onClose,
}: {
  generation: Generation | undefined;
  actions: PictureActions;
  onClose: () => void;
}) {
  const bloom = useBloom();
  const ready = generation?.status === 'ready' ? generation : undefined;
  const url = useFile(ready ? `/generations/${ready.id}/image` : null);
  const copy = useCopyPrompt();
  const download = useDownload();
  const made = usePainterModels().find(model => model.model === ready?.model);
  return (
    <Dialog open={Boolean(ready)} onOpenChange={open => !open && onClose()}>
      {ready && (
        <DialogPanel
          aria-describedby={undefined}
          // The picture, not the close button, is what opening it is for.
          onOpenAutoFocus={event => event.preventDefault()}
          className="fixed inset-0 z-50 flex flex-col bg-background outline-none data-[state=closed]:motion-exit data-[state=open]:motion-enter md:inset-6 md:flex-row md:overflow-hidden md:rounded-(--radius-dialog) md:border md:shadow-(--shadow-overlay)"
        >
          <div className="relative flex min-h-0 flex-1 items-center justify-center bg-muted p-4 md:p-8">
            {url ? (
              <img
                src={url}
                alt={ready.prompt}
                className="max-h-full max-w-full rounded-(--radius-chip) object-contain shadow-(--shadow-raised) motion-enter"
              />
            ) : (
              <Spinner className="text-muted-foreground" />
            )}
          </div>
          <aside className="flex max-h-[45dvh] w-full shrink-0 flex-col gap-6 overflow-y-auto border-t p-6 md:max-h-none md:w-96 md:border-t-0 md:border-l">
            <div className="flex items-start justify-between gap-3">
              <DialogTitle className="text-base leading-relaxed font-medium">
                {ready.prompt}
              </DialogTitle>
              <div className="-mt-1 -mr-2 flex shrink-0">
                <Button
                  size="icon-sm"
                  variant="ghost"
                  aria-label="Copy prompt"
                  title="Copy prompt"
                  onClick={() => void copy(ready.prompt)}
                >
                  <CopyIcon />
                </Button>
                <Button
                  size="icon-sm"
                  variant="ghost"
                  aria-label="Close"
                  onClick={onClose}
                >
                  <XIcon />
                </Button>
              </div>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" onClick={() => void download(ready)}>
                <DownloadIcon />
                Download
              </Button>
              <Button
                size="sm"
                variant="secondary"
                onClick={() => actions.onReuse(ready)}
              >
                <RotateCcwIcon />
                Use this prompt
              </Button>
              <Button
                size="icon-sm"
                variant="destructive-ghost"
                aria-label="Delete"
                title="Delete"
                onClick={() => actions.onDelete(ready)}
              >
                <Trash2Icon />
              </Button>
            </div>
            <dl className="divide-y text-caption">
              <Detail label="Shape">{ASPECTS[ready.aspect].label}</Detail>
              <Detail label="Made">
                {new Date(ready.created_at).toLocaleString(bloom.locale, {
                  dateStyle: 'medium',
                  timeStyle: 'short',
                })}
              </Detail>
              <Advanced>
                <Detail label="Model">
                  {made ? (
                    <span className="inline-flex items-center gap-2">
                      <ModelMark model={made} size={16} />
                      {made.name}
                    </span>
                  ) : (
                    ready.model
                  )}
                </Detail>
                <Detail label="Size">
                  {ready.width} × {ready.height}
                </Detail>
                <Detail label="Steps">{ready.steps}</Detail>
                <Detail label="Seed">
                  <span className="font-mono">{ready.seed}</span>
                </Detail>
                <Detail label="Took">
                  {(ready.duration_ms / 1000).toLocaleString(bloom.locale, {
                    maximumFractionDigits: 1,
                  })}{' '}
                  s
                </Detail>
              </Advanced>
            </dl>
          </aside>
        </DialogPanel>
      )}
    </Dialog>
  );
}
