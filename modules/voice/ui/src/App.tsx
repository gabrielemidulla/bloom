/**
 * Voice's page: record or upload on the left, the notes Voice makes of
 * them below, and the open note on the right. The open note is the page's
 * route, `/notes/<id>`.
 */

import {Button, cn, Spinner} from '@bloom/ui';
import {EmptyState, SplitView} from '@bloom/ui/page';
import {useApi, useBloom, useRoute} from '@bloom/ui/react';
import {AudioLinesIcon, MicIcon, UploadIcon} from 'lucide-react';
import {useCallback, useEffect, useRef, useState} from 'react';

import {listNotes, type Note} from './api';
import {client} from './api/client.gen';
import {NoteView, processing, when} from './note';
import {explain, problemOf} from './problems';

/** Media types for files the browser does not label. */
const TYPES: Record<string, string> = {
  '.m4a': 'audio/mp4',
  '.mp3': 'audio/mpeg',
  '.wav': 'audio/wav',
  '.ogg': 'audio/ogg',
  '.opus': 'audio/ogg',
  '.webm': 'audio/webm',
  '.flac': 'audio/flac',
};

/** Names a recording after its media type, so the backend can tell it. */
function recordingName(type: string): string {
  const extension = type.includes('mp4')
    ? '.m4a'
    : type.includes('ogg')
      ? '.ogg'
      : '.webm';
  return `recording${extension}`;
}

function Capture({onNote}: {onNote: (note: Note) => void}) {
  const bloom = useBloom();
  const file = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [dropping, setDropping] = useState(false);

  async function upload(audio: Blob, name: string) {
    const extension = /\.\w+$/.exec(name)?.[0].toLowerCase() ?? '';
    const type = audio.type || TYPES[extension] || 'application/octet-stream';
    setBusy(true);
    try {
      // A raw body, which the typed client does not send: plain fetch.
      const response = await bloom.fetch(
        `/notes?filename=${encodeURIComponent(name)}`,
        {method: 'POST', headers: {'Content-Type': type}, body: audio},
      );
      if (!response.ok) {
        bloom.toast(explain(await problemOf(response)).join(' '), 'error');
        return;
      }
      onNote((await response.json()) as Note);
    } catch {
      bloom.toast(explain({code: 'offline'}).join(' '), 'error');
    } finally {
      setBusy(false);
    }
  }

  async function record() {
    if (!bloom.recordAudio) return;
    let blob: Blob;
    try {
      blob = await bloom.recordAudio();
    } catch (error) {
      // The host has already said why when the microphone was refused.
      const code = (error as {code?: string}).code;
      if (code !== 'cancelled' && code !== 'denied') {
        bloom.toast('Could not record. Upload a recording instead.', 'error');
      }
      return;
    }
    void upload(blob, recordingName(blob.type || 'audio/webm'));
  }

  return (
    <div
      onDragOver={event => {
        event.preventDefault();
        setDropping(true);
      }}
      onDragLeave={() => setDropping(false)}
      onDrop={event => {
        event.preventDefault();
        setDropping(false);
        const [dropped] = event.dataTransfer.files;
        if (dropped) void upload(dropped, dropped.name);
      }}
      className={cn(
        'rounded-xl border bg-card p-(--space-card) shadow-xs transition-colors',
        dropping && 'border-ring',
      )}
    >
      {busy ? (
        <div className="flex h-(--control-height) items-center gap-3 text-muted-foreground">
          <Spinner />
          Uploading…
        </div>
      ) : (
        <div className="flex flex-wrap gap-2">
          {bloom.recordAudio && (
            <Button className="flex-1" onClick={record}>
              <MicIcon />
              Record
            </Button>
          )}
          <Button
            variant={bloom.recordAudio ? 'secondary' : 'default'}
            className="flex-1"
            onClick={() => file.current?.click()}
          >
            <UploadIcon />
            Upload
          </Button>
        </div>
      )}
      <p className="mt-3 text-caption leading-relaxed text-muted-foreground">
        {bloom.recordAudio
          ? 'Speak a thought, a meeting or a list. Voice writes it down and sums it up, on this machine.'
          : 'Choose a recording, such as a voice memo. Voice writes it down and sums it up, on this machine.'}
      </p>
      <input
        ref={file}
        type="file"
        accept="audio/*,video/*"
        hidden
        onChange={event => {
          const [chosen] = event.target.files ?? [];
          event.target.value = '';
          if (chosen) void upload(chosen, chosen.name);
        }}
      />
    </div>
  );
}

function NoteList({notes, current}: {notes: Note[]; current?: string}) {
  const bloom = useBloom();
  if (!notes.length) {
    return (
      <p className="px-3 py-2 text-muted-foreground">Your notes appear here.</p>
    );
  }
  return (
    <ol className="flex flex-col gap-0.5">
      {notes.map(note => {
        const failed = note.status === 'failed';
        const title = processing(note)
          ? 'New recording'
          : note.title || (failed ? 'Not transcribed' : 'Note');
        return (
          <li key={note.id}>
            <button
              type="button"
              aria-current={note.id === current ? 'page' : undefined}
              onClick={() => bloom.navigate(`/notes/${note.id}`)}
              className="flex w-full flex-col gap-1 rounded-md px-3 py-2.5 text-left transition-colors hover:bg-accent aria-[current]:bg-accent"
            >
              <span className="flex w-full items-baseline gap-3">
                <span className="min-w-0 flex-1 truncate font-medium">
                  {title}
                </span>
                <time className="shrink-0 text-xs text-muted-foreground">
                  {when(note.created_at, bloom.locale)}
                </time>
              </span>
              {processing(note) ? (
                <span className="flex items-center gap-1.5 text-caption text-muted-foreground">
                  <Spinner className="size-3" />
                  {note.status === 'transcribing'
                    ? 'Transcribing…'
                    : 'Summarizing…'}
                </span>
              ) : failed ? (
                <span className="text-caption text-destructive">
                  {explain(note.error)[0]}
                </span>
              ) : (
                <span className="line-clamp-2 text-caption text-muted-foreground">
                  {note.summary}
                </span>
              )}
            </button>
          </li>
        );
      })}
    </ol>
  );
}

function noteOf(route: string): string | undefined {
  return /^\/notes\/(\w+)$/.exec(route)?.[1];
}

export function App() {
  const bloom = useBloom();
  useApi(client);
  const current = noteOf(useRoute());
  const [notes, setNotes] = useState<Note[]>();

  const replace = useCallback((note: Note) => {
    setNotes((list = []) =>
      list.some(n => n.id === note.id)
        ? list.map(n => (n.id === note.id ? note : n))
        : [note, ...list],
    );
  }, []);

  useEffect(() => {
    listNotes().then(setNotes, () => {
      setNotes([]);
      bloom.toast('Could not load your notes.', 'error');
    });
  }, [bloom]);

  // Refresh while Voice is working on a note.
  const working = notes?.some(processing) ?? false;
  useEffect(() => {
    if (!working) return;
    const timer = setInterval(() => {
      listNotes().then(setNotes, () => {});
    }, 1500);
    return () => clearInterval(timer);
  }, [working]);

  const note = notes?.find(n => n.id === current);
  useEffect(() => {
    if (notes && current && !note) bloom.navigate('/', {replace: true});
    if (!current) bloom.setTitle('Voice');
  }, [bloom, notes, current, note]);

  if (!notes) return null;
  return (
    <SplitView
      asideLabel="Notes"
      showAside={!note}
      aside={
        <div className="flex flex-col gap-8 p-(--space-page) md:px-5">
          <Capture
            onNote={created => {
              replace(created);
              bloom.navigate(`/notes/${created.id}`);
            }}
          />
          <section className="flex flex-col gap-2">
            <h2 className="px-3 text-xs font-medium text-muted-foreground">
              Notes
            </h2>
            <NoteList notes={notes} current={current} />
          </section>
        </div>
      }
    >
      {note ? (
        <NoteView
          key={note.id}
          note={note}
          onChange={replace}
          onDelete={() => {
            setNotes(list => list?.filter(n => n.id !== note.id));
            bloom.navigate('/', {replace: true});
          }}
        />
      ) : (
        <div className="flex flex-1 items-center justify-center p-(--space-page)">
          <EmptyState
            className="w-full max-w-md border-0"
            icon={<AudioLinesIcon />}
            title={notes.length ? 'Pick a note' : 'No notes yet'}
            description={
              notes.length
                ? 'Its summary and transcript show here.'
                : `${
                    bloom.recordAudio
                      ? 'Record or upload something.'
                      : 'Upload a recording.'
                  } Its transcript and a summary show here.`
            }
          />
        </div>
      )}
    </SplitView>
  );
}
