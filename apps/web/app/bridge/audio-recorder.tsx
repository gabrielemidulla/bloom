import type {BridgeErrorCode} from '@bloom/sdk/protocol';
import {MicIcon, MicOffIcon} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';

import {Spinner} from '~/components/form';
import {Button} from '~/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '~/components/ui/dialog';

/** A request the host turned down, with the code the module sees. */
export class BridgeRefusal extends Error {
  constructor(
    message: string,
    readonly code: BridgeErrorCode,
  ) {
    super(message);
  }
}

/**
 * Whether this page may record at all. Browsers only offer the microphone
 * to secure contexts: HTTPS, or localhost. Over plain HTTP on a LAN address
 * there is no `getUserMedia`, so modules are not offered `recordAudio`.
 */
export const canRecordAudio = () =>
  typeof window !== 'undefined' &&
  window.isSecureContext &&
  !!navigator.mediaDevices?.getUserMedia &&
  'MediaRecorder' in window;

type Phase = 'starting' | 'recording' | 'denied' | 'missing';

interface Session {
  resolve(blob: Blob): void;
  reject(error: BridgeRefusal): void;
  stream?: MediaStream;
  recorder?: MediaRecorder;
  context?: AudioContext;
  frame: number;
}

const clock = (seconds: number) =>
  `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;

/**
 * Records audio for a module's page, which a sandboxed frame cannot do
 * itself. `record` opens a small recorder; it resolves with the recording
 * on Stop and rejects on Cancel or when the microphone is refused.
 */
export function useAudioRecorder(moduleName: string) {
  const [phase, setPhase] = useState<Phase>();
  const [seconds, setSeconds] = useState(0);
  const session = useRef<Session>(undefined);
  const level = useRef<HTMLSpanElement>(null);

  function release() {
    const current = session.current;
    if (!current) return;
    cancelAnimationFrame(current.frame);
    current.stream?.getTracks().forEach(track => track.stop());
    void current.context?.close();
    session.current = undefined;
  }

  function refuse(code: BridgeErrorCode, message: string) {
    const current = session.current;
    if (current?.recorder?.state === 'recording') {
      // Drop what was recorded: the module gets nothing.
      current.recorder.ondataavailable = null;
      current.recorder.onstop = null;
      current.recorder.stop();
    }
    release();
    current?.reject(new BridgeRefusal(message, code));
    setPhase(undefined);
  }

  // Whatever is still recording stops with the page that asked for it.
  useEffect(() => () => refuse('cancelled', 'The page closed.'), []);

  async function start(current: Session) {
    try {
      current.stream = await navigator.mediaDevices.getUserMedia({
        audio: true,
      });
    } catch (error) {
      if (session.current !== current) return;
      setPhase(
        (error as Error).name === 'NotFoundError' ? 'missing' : 'denied',
      );
      return;
    }
    if (session.current !== current) {
      current.stream.getTracks().forEach(track => track.stop());
      return;
    }

    const chunks: Blob[] = [];
    const recorder = new MediaRecorder(current.stream);
    current.recorder = recorder;
    recorder.ondataavailable = event => chunks.push(event.data);
    recorder.onstop = () => {
      release();
      current.resolve(
        new Blob(chunks, {type: recorder.mimeType || 'audio/webm'}),
      );
      setPhase(undefined);
    };

    // A ring that swells with the voice, so people see they are heard.
    current.context = new AudioContext();
    const analyser = current.context.createAnalyser();
    analyser.fftSize = 512;
    current.context.createMediaStreamSource(current.stream).connect(analyser);
    const samples = new Uint8Array(analyser.fftSize);
    const started = Date.now();
    const tick = () => {
      analyser.getByteTimeDomainData(samples);
      let peak = 0;
      for (const sample of samples)
        peak = Math.max(peak, Math.abs(sample - 128));
      if (level.current) {
        level.current.style.transform = `scale(${1 + Math.min(peak / 64, 0.6)})`;
      }
      setSeconds(Math.floor((Date.now() - started) / 1000));
      current.frame = requestAnimationFrame(tick);
    };

    recorder.start();
    setSeconds(0);
    setPhase('recording');
    tick();
  }

  function record(): Promise<Blob> {
    if (!canRecordAudio()) {
      return Promise.reject(
        new BridgeRefusal('This browser cannot record here.', 'unavailable'),
      );
    }
    if (session.current) {
      return Promise.reject(
        new BridgeRefusal('A recording is already going.', 'unavailable'),
      );
    }
    return new Promise((resolve, reject) => {
      const current: Session = {resolve, reject, frame: 0};
      session.current = current;
      setPhase('starting');
      void start(current);
    });
  }

  function close() {
    if (phase === 'denied') {
      refuse('denied', 'The microphone was not allowed.');
    } else if (phase === 'missing') {
      refuse('unavailable', 'No microphone was found.');
    } else {
      refuse('cancelled', 'The recording was cancelled.');
    }
  }

  const failed = phase === 'denied' || phase === 'missing';
  const sheet = (
    <Dialog open={phase !== undefined} onOpenChange={open => !open && close()}>
      <DialogContent
        className="max-w-sm gap-8 outline-none"
        // Focus the sheet itself: a ring on Cancel reads as a choice made.
        onOpenAutoFocus={event => {
          event.preventDefault();
          (event.currentTarget as HTMLElement).focus();
        }}
      >
        <DialogHeader>
          <DialogTitle>
            {failed
              ? 'Can’t use the microphone'
              : `Recording for ${moduleName}`}
          </DialogTitle>
          <DialogDescription>
            {phase === 'denied'
              ? 'Bloom was not allowed to use the microphone. Allow it in the browser’s site settings, then try again.'
              : phase === 'missing'
                ? 'No microphone was found. Connect one, then try again.'
                : `When you stop, ${moduleName} gets the recording.`}
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col items-center gap-4 py-2">
          <div className="relative flex size-24 items-center justify-center">
            {phase === 'recording' && (
              <span
                ref={level}
                aria-hidden
                className="absolute inset-0 rounded-full bg-destructive/12 transition-transform duration-(--duration-fast)"
              />
            )}
            <span
              className={
                failed
                  ? 'relative flex size-16 items-center justify-center rounded-full bg-muted text-muted-foreground'
                  : 'relative flex size-16 items-center justify-center rounded-full bg-destructive text-background'
              }
            >
              {phase === 'starting' ? (
                <Spinner className="size-5" />
              ) : failed ? (
                <MicOffIcon className="size-6" />
              ) : (
                <MicIcon className="size-6" />
              )}
            </span>
          </div>
          {!failed && (
            <p
              className="text-3xl font-semibold tracking-tight tabular-nums"
              aria-live="off"
              aria-label={
                phase === 'recording' ? `${seconds} seconds` : undefined
              }
            >
              {phase === 'recording' ? clock(seconds) : '0:00'}
            </p>
          )}
        </div>
        <DialogFooter>
          {failed ? (
            <Button variant="secondary" onClick={close}>
              Close
            </Button>
          ) : (
            <>
              <Button variant="secondary" onClick={close}>
                Cancel
              </Button>
              <Button
                disabled={phase !== 'recording'}
                onClick={() => session.current?.recorder?.stop()}
              >
                Stop
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );

  return {record, sheet};
}
