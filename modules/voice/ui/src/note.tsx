import {Button, Spinner} from '@bloom/ui';
import {Notice} from '@bloom/ui/page';
import {useBloom} from '@bloom/ui/react';
import {
  ArrowLeftIcon,
  CheckIcon,
  PlayIcon,
  SquareIcon,
  Trash2Icon,
  Volume2Icon,
} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';

import {deleteNote, retryNote, type Note} from './api';
import {explain, MODEL_PROBLEMS, problemOf} from './problems';

export const processing = (note: Note) =>
  note.status === 'transcribing' || note.status === 'summarizing';

/** When a note was made: the time today, else the date. */
export function when(iso: string, locale: string, long = false): string {
  const date = new Date(iso);
  const today = date.toDateString() === new Date().toDateString();
  const options: Intl.DateTimeFormatOptions = long
    ? {dateStyle: 'long', timeStyle: 'short'}
    : today
      ? {timeStyle: 'short'}
      : {month: 'short', day: 'numeric'};
  return new Intl.DateTimeFormat(locale, options).format(date);
}

const STEPS = [
  ['transcribing', 'Writing down what was said'],
  ['summarizing', 'Summing it up'],
] as const;

type Track = 'speech' | 'recording';

/** One sound at a time: the summary read aloud, or the recording. */
function usePlayer() {
  const bloom = useBloom();
  const audio = useRef<HTMLAudioElement>(null);
  const urls = useRef(new Map<string, string>());
  const [playing, setPlaying] = useState<Track>();
  const [loading, setLoading] = useState<Track>();

  useEffect(
    () => () => {
      audio.current?.pause();
      urls.current.forEach(url => URL.revokeObjectURL(url));
    },
    [],
  );

  function stop() {
    audio.current?.pause();
    setPlaying(undefined);
  }

  async function toggle(
    track: Track,
    key: string,
    init: () => Promise<Response>,
  ) {
    if (playing === track) return stop();
    stop();
    let url = urls.current.get(key);
    if (!url) {
      setLoading(track);
      try {
        const response = await init();
        if (!response.ok) throw await problemOf(response);
        url = URL.createObjectURL(await response.blob());
        urls.current.set(key, url);
      } catch (problem) {
        bloom.toast(explain(problem as {code?: string}).join(' '), 'error');
        return;
      } finally {
        setLoading(undefined);
      }
    }
    const player = new Audio(url);
    audio.current = player;
    player.addEventListener('ended', () => setPlaying(undefined));
    try {
      await player.play();
      setPlaying(track);
    } catch {
      bloom.toast('Your browser wants another click before it plays sound.');
    }
  }

  return {playing, loading, toggle, stop};
}

function Steps({note}: {note: Note}) {
  const at = STEPS.findIndex(([status]) => status === note.status);
  return (
    <ol className="flex flex-col gap-3">
      {STEPS.map(([status, label], index) => (
        <li
          key={status}
          className={
            index > at
              ? 'flex items-center gap-3 text-muted-foreground'
              : 'flex items-center gap-3'
          }
        >
          <span className="flex size-5 items-center justify-center">
            {index < at ? (
              <CheckIcon className="size-4 text-success" />
            ) : index === at ? (
              <Spinner />
            ) : (
              <span className="size-1.5 rounded-full bg-border" />
            )}
          </span>
          {label}
        </li>
      ))}
    </ol>
  );
}

function Section({label, text}: {label: string; text: string}) {
  return (
    <section className="flex flex-col gap-2">
      <h2 className="text-xs font-medium text-muted-foreground">{label}</h2>
      <p className="text-[0.9375rem] leading-7 whitespace-pre-line">{text}</p>
    </section>
  );
}

/** A note: how far Voice has got, then its summary and transcript. */
export function NoteView({
  note,
  onChange,
  onDelete,
}: {
  note: Note;
  onChange: (note: Note) => void;
  onDelete: () => void;
}) {
  const bloom = useBloom();
  const player = usePlayer();
  const title = processing(note) ? 'New recording' : note.title || 'Note';

  useEffect(() => bloom.setTitle(title), [bloom, title]);

  async function retry() {
    try {
      onChange(await retryNote({note_id: note.id}));
    } catch {
      bloom.toast('Could not try again. Reload the page.', 'error');
    }
  }

  async function remove() {
    const confirmed = await bloom.confirm({
      title: 'Delete this note?',
      message: 'Its recording, transcript and summary are deleted for good.',
      confirmLabel: 'Delete',
      destructive: true,
    });
    if (!confirmed) return;
    try {
      await deleteNote({note_id: note.id});
    } catch {
      bloom.toast('Could not delete the note.', 'error');
      return;
    }
    player.stop();
    onDelete();
  }

  const [problem, hint] = explain(note.error);
  return (
    <div className="flex-1 overflow-y-auto">
      <article className="mx-auto flex w-full max-w-2xl flex-col gap-8 p-(--space-page) motion-enter">
        <header className="flex flex-col gap-1">
          <Button
            variant="ghost"
            size="sm"
            className="mb-3 -ml-3 self-start text-muted-foreground md:hidden"
            onClick={() => bloom.navigate('/')}
          >
            <ArrowLeftIcon />
            Notes
          </Button>
          <h1 className="text-[1.75rem] leading-tight font-semibold tracking-tight">
            {title}
          </h1>
          <p className="text-muted-foreground">
            {when(note.created_at, bloom.locale, true)}
          </p>
        </header>

        {processing(note) && <Steps note={note} />}
        {note.status === 'failed' && (
          <Notice title={problem} description={hint}>
            <Button variant="secondary" onClick={retry}>
              Try again
            </Button>
            {MODEL_PROBLEMS.has(note.error?.code ?? '') && (
              <Button
                variant="secondary"
                onClick={() =>
                  bloom.navigate('/models?tab=roles', {host: true})
                }
              >
                Open Models
              </Button>
            )}
          </Notice>
        )}

        <div className="flex flex-wrap items-center gap-2">
          {note.status === 'ready' && (
            <Button
              disabled={player.loading === 'speech'}
              onClick={() =>
                player.toggle('speech', `${note.id}:${note.summary}`, () =>
                  bloom.fetch('/speech', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                      text: `${note.title}. ${note.summary}`,
                    }),
                  }),
                )
              }
            >
              {player.loading === 'speech' ? (
                <Spinner />
              ) : player.playing === 'speech' ? (
                <SquareIcon />
              ) : (
                <Volume2Icon />
              )}
              {player.playing === 'speech' ? 'Stop' : 'Read aloud'}
            </Button>
          )}
          <Button
            variant="secondary"
            disabled={player.loading === 'recording'}
            onClick={() =>
              player.toggle('recording', note.id, () =>
                bloom.fetch(`/notes/${note.id}/audio`),
              )
            }
          >
            {player.loading === 'recording' ? (
              <Spinner />
            ) : player.playing === 'recording' ? (
              <SquareIcon />
            ) : (
              <PlayIcon />
            )}
            {player.playing === 'recording' ? 'Stop' : 'Recording'}
          </Button>
          <Button
            variant="destructive-ghost"
            size="icon"
            className="ml-auto"
            aria-label="Delete note"
            title="Delete"
            onClick={remove}
          >
            <Trash2Icon />
          </Button>
        </div>

        {note.summary && <Section label="Summary" text={note.summary} />}
        {note.transcript && (
          <Section label="Transcript" text={note.transcript} />
        )}
      </article>
    </div>
  );
}
