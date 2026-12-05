import {
  ArrowDownIcon,
  ChevronRightIcon,
  CircleAlertIcon,
  SquareIcon,
} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';

import {cn} from '../cn';
import {BloomIcon} from '../components/bloom-icon';
import {Button} from '../components/button';
import {ComposerDock, DOCK} from './composer';

/** Within this many pixels of the end, the thread follows what is written. */
const FOLLOW_PX = 64;

/**
 * A chat's page below the host's top bar: the turns in a reading column,
 * and the composer docked under them. The thread follows what is written
 * while the reader is at its end; scrolled up, a button jumps back.
 */
export function Thread({
  composer,
  phone,
  horizon,
  className,
  children,
}: {
  composer: React.ReactNode;
  /** Lay it out for a phone: the content area is that narrow. */
  phone: boolean;
  /** Art at the top of the thread, which scrolls away with it. */
  horizon?: React.ReactNode;
  className?: string;
  /** The turns, each an `<li>`. */
  children: React.ReactNode;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLOListElement>(null);
  const dock = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  const [following, setFollowing] = useState(true);
  const [scrolled, setScrolled] = useState(false);
  const [dockHeight, setDockHeight] = useState(0);

  useEffect(() => {
    const element = scroller.current!;
    const follow = () => {
      if (pinned.current) element.scrollTop = element.scrollHeight;
    };
    const observer = new ResizeObserver(() => {
      setDockHeight(dock.current!.offsetHeight);
      follow();
    });
    observer.observe(content.current!);
    observer.observe(dock.current!);
    follow();
    return () => observer.disconnect();
  }, []);

  return (
    <div className={cn('relative min-h-0 flex-1', className)}>
      <div
        ref={scroller}
        onScroll={event => {
          const {scrollHeight, scrollTop, clientHeight} = event.currentTarget;
          pinned.current = scrollHeight - scrollTop - clientHeight < FOLLOW_PX;
          setFollowing(pinned.current);
          setScrolled(scrollTop > 0);
        }}
        className="absolute inset-0 overflow-y-auto"
      >
        {horizon && (
          <div
            aria-hidden
            className="pointer-events-none absolute inset-x-0 top-0 h-50 opacity-35 [mask-image:linear-gradient(#000,transparent)]"
          >
            {horizon}
          </div>
        )}
        <ol
          ref={content}
          aria-live="polite"
          className={cn(
            'relative mx-auto flex flex-col gap-6',
            phone ? 'px-4' : 'px-6',
          )}
          style={{
            maxWidth: DOCK.width,
            paddingTop: `calc(${DOCK.topBar} + 2rem)`,
            // The composer's height and 32 px; the dock adds 24 px of fade.
            paddingBottom: dockHeight + 8,
          }}
        >
          {children}
        </ol>
      </div>
      {/* Under the host's top bar, once the thread runs beneath it. */}
      <div
        aria-hidden
        className={cn(
          'pointer-events-none absolute inset-x-0 top-0 bg-linear-to-b from-background from-70% to-transparent transition-opacity duration-(--duration-fast)',
          scrolled ? 'opacity-100' : 'opacity-0',
        )}
        style={{height: `calc(${DOCK.topBar} + 1rem)`}}
      />
      <ComposerDock
        ref={dock}
        phone={phone}
        className="bg-linear-to-b from-transparent to-background to-[1.5rem] pt-6"
      >
        <Button
          variant="secondary"
          size="icon"
          aria-label="Jump to latest"
          title="Jump to latest"
          tabIndex={following ? -1 : 0}
          onClick={() => {
            pinned.current = true;
            setFollowing(true);
            scroller.current!.scrollTo({
              top: scroller.current!.scrollHeight,
              behavior: 'smooth',
            });
          }}
          className={cn(
            'absolute bottom-full left-1/2 mb-3 size-9 -translate-x-1/2 bg-card shadow-sm transition-[opacity,transform] duration-(--duration-fast) ease-out',
            following && 'pointer-events-none translate-y-1 opacity-0',
          )}
        >
          <ArrowDownIcon />
        </Button>
        {composer}
      </ComposerDock>
    </div>
  );
}

/**
 * One turn. The person's words sit in a bubble with `actions` (copy, edit)
 * under it on hover; the assistant's are the page's text, with `actions`
 * under them: always on the last turn, on hover on the others.
 */
export function Message({
  role,
  actions,
  last = false,
  className,
  children,
}: {
  role: 'user' | 'assistant';
  actions?: React.ReactNode;
  /** The last of its role: its actions show without hovering. */
  last?: boolean;
  className?: string;
  children: React.ReactNode;
}) {
  const shown =
    'opacity-0 transition-opacity duration-(--duration-fast) group-focus-within/message:opacity-100 group-hover/message:opacity-100';
  if (role === 'user') {
    return (
      <li
        className={cn(
          'group/message flex flex-col items-end gap-1 motion-enter slide-in-from-bottom-2',
          className,
        )}
      >
        <div className="max-w-[80%] rounded-xl bg-secondary px-4 py-2.5 text-[0.9375rem] leading-[1.55] break-words whitespace-pre-wrap text-secondary-foreground max-sm:max-w-[88%]">
          {children}
        </div>
        {actions && (
          <div
            className={cn(
              '-mr-1.5 flex items-center',
              shown,
              last && 'pointer-coarse:opacity-100',
            )}
          >
            {actions}
          </div>
        )}
      </li>
    );
  }
  return (
    <li className={cn('group/message flex flex-col gap-3', className)}>
      {children}
      {actions && (
        <div
          className={cn(
            '-ml-1.5 flex items-center gap-1',
            shown,
            last && 'opacity-100',
          )}
        >
          {actions}
        </div>
      )}
    </li>
  );
}

/** Seconds since `since`, ticking while `running`. */
function useSeconds(since: number, running: boolean): number {
  const [now, setNow] = useState(since);
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [running]);
  return Math.max(0, Math.round((now - since) / 1000));
}

/** After this long, the thinking label also says for how long. */
const SAY_SECONDS_AFTER = 3;

/**
 * The Bloom mark, breathing while the assistant thinks: with "Thinking"
 * before the first word, alone under the words while it writes. Still,
 * while it waits for the person.
 */
export function ThinkingMark({
  since,
  label = true,
  paused = false,
  className,
}: {
  /** When the turn started, in milliseconds since the epoch. */
  since?: number;
  label?: boolean;
  paused?: boolean;
  className?: string;
}) {
  const [start] = useState(() => since ?? Date.now());
  const seconds = useSeconds(start, label && !paused);
  return (
    <div
      role="status"
      className={cn(
        'flex h-6 items-center gap-2.5 text-sm text-muted-foreground motion-enter',
        className,
      )}
    >
      <BloomIcon
        className={cn(
          'size-5 text-foreground',
          !paused && 'animate-breathe motion-reduce:animate-none',
        )}
      />
      {label ? (
        <span>
          Thinking
          {seconds >= SAY_SECONDS_AFTER && ` · ${seconds}s`}
        </span>
      ) : (
        <span className="sr-only">Writing</span>
      )}
    </div>
  );
}

/**
 * What a reasoning model thought before it answered: "Thought for 6s",
 * open to read. While it thinks it reads "Thinking…" and can be opened.
 */
export function ReasoningRow({
  text,
  seconds,
  live = false,
}: {
  text: string;
  seconds?: number | null;
  live?: boolean;
}) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(value => !value)}
        className="-ml-0.5 flex items-center gap-1.5 text-[0.84375rem] text-muted-foreground transition-colors duration-(--duration-fast) hover:text-foreground"
      >
        <ChevronRightIcon
          className={cn(
            'size-4 transition-transform duration-(--duration-fast)',
            open && 'rotate-90',
          )}
        />
        {live ? 'Thinking…' : `Thought for ${Math.max(1, seconds ?? 1)}s`}
      </button>
      {open && (
        <p className="mt-2 border-l-2 pl-3 text-sm leading-[1.6] whitespace-pre-wrap text-muted-foreground motion-enter">
          {text}
        </p>
      )}
    </div>
  );
}

/** Why a turn ended without an answer, and the way on. */
export function ErrorRow({
  message,
  detail,
  action,
  onAction,
}: {
  message: string;
  /** A muted second line, such as the problem's code in Advanced. */
  detail?: React.ReactNode;
  action?: string;
  onAction?: () => void;
}) {
  return (
    <div role="alert" className="flex items-center gap-2.5 motion-enter">
      <CircleAlertIcon className="size-4 shrink-0 text-destructive" />
      <div className="min-w-0 text-sm">
        <p>{message}</p>
        {detail && (
          <p className="font-mono text-xs text-muted-foreground">{detail}</p>
        )}
      </div>
      {action && onAction && (
        <Button variant="ghost" size="sm" onClick={onAction}>
          {action}
        </Button>
      )}
    </div>
  );
}

/** A turn the person stopped, which they may let carry on. */
export function StoppedRow({onContinue}: {onContinue?: () => void}) {
  return (
    <div className="flex items-center gap-2 text-[0.8125rem] text-muted-foreground">
      <SquareIcon className="size-3 fill-current" />
      Stopped
      {onContinue && (
        <Button variant="ghost" size="sm" onClick={onContinue}>
          Continue
        </Button>
      )}
    </div>
  );
}

/**
 * The person's last message, being edited in place. Sending it replaces
 * it and everything after it.
 */
export function EditMessage({
  initial,
  onCancel,
  onSend,
}: {
  initial: string;
  onCancel: () => void;
  onSend: (text: string) => void;
}) {
  const [text, setText] = useState(initial);
  const send = () => text.trim() && onSend(text.trim());
  return (
    <li className="flex flex-col rounded-xl border bg-card shadow-sm focus-within:border-foreground/25">
      <textarea
        autoFocus
        value={text}
        aria-label="Edit your message"
        maxLength={32000}
        onChange={event => setText(event.target.value)}
        onFocus={event =>
          event.currentTarget.setSelectionRange(text.length, text.length)
        }
        onKeyDown={event => {
          if (event.nativeEvent.isComposing) return;
          if (event.key === 'Escape') onCancel();
          if (
            event.key === 'Enter' &&
            (event.metaKey || event.ctrlKey || !event.shiftKey)
          ) {
            event.preventDefault();
            send();
          }
        }}
        className="block max-h-[40dvh] w-full resize-none bg-transparent px-4 pt-3 text-[0.9375rem] leading-6 outline-none field-sizing-content"
      />
      <div className="flex justify-end gap-2 p-2.5">
        <Button variant="ghost" size="sm" onClick={onCancel}>
          Cancel
        </Button>
        <Button size="sm" disabled={!text.trim()} onClick={send}>
          Send
        </Button>
      </div>
    </li>
  );
}
