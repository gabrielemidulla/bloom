import {
  ArrowUpIcon,
  BanIcon,
  CheckIcon,
  ClockIcon,
  EyeIcon,
  PencilIcon,
  ShieldAlertIcon,
  SquareIcon,
  TriangleAlertIcon,
  XIcon,
} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';

import {cn} from '../cn';
import {Button} from '../components/button';
import {Spinner} from '../components/form';

/**
 * A scrolling thread that follows what is written at its end, unless the
 * reader scrolled up to read something else.
 */
function MessageList({
  className,
  children,
}: {
  className?: string;
  children: React.ReactNode;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLOListElement>(null);
  const pinned = useRef(true);

  useEffect(() => {
    const element = scroller.current!;
    const follow = () => {
      if (pinned.current) element.scrollTop = element.scrollHeight;
    };
    const observer = new ResizeObserver(follow);
    observer.observe(content.current!);
    follow();
    return () => observer.disconnect();
  }, []);

  return (
    <div
      ref={scroller}
      onScroll={event => {
        const {scrollHeight, scrollTop, clientHeight} = event.currentTarget;
        pinned.current = scrollHeight - scrollTop - clientHeight < 64;
      }}
      className={cn(
        'min-h-0 flex-1 overflow-y-auto px-(--space-page) pt-(--space-page) pb-6',
        className,
      )}
    >
      <ol
        ref={content}
        aria-live="polite"
        className="mx-auto flex max-w-3xl flex-col gap-8"
      >
        {children}
      </ol>
    </div>
  );
}

/**
 * One turn of the thread. The person's words sit in a bubble; the
 * assistant's are the page's text, with `actions` (copy, …) under them.
 */
function Message({
  role,
  actions,
  className,
  children,
}: {
  role: 'user' | 'assistant';
  actions?: React.ReactNode;
  className?: string;
  children: React.ReactNode;
}) {
  if (role === 'user') {
    return (
      <li
        className={cn(
          'max-w-[85%] self-end rounded-xl bg-secondary px-4 py-2.5 text-[0.9375rem] break-words whitespace-pre-wrap text-secondary-foreground',
          className,
        )}
      >
        {children}
      </li>
    );
  }
  return (
    <li className={cn('group/message flex flex-col gap-3', className)}>
      {children}
      {actions && (
        <div className="-ml-1.5 flex items-center gap-2 opacity-0 transition-opacity group-last/message:opacity-100 group-focus-within/message:opacity-100 group-hover/message:opacity-100 pointer-coarse:opacity-100">
          {actions}
        </div>
      )}
    </li>
  );
}

/** A breathing dot while the reply has not started, with a note if slow. */
function Typing({note}: {note?: string}) {
  return (
    <div className="flex min-h-6 items-center gap-3 text-muted-foreground">
      <span className="size-2.5 animate-pulse rounded-full bg-foreground motion-reduce:animate-none" />
      {note}
    </div>
  );
}

/** How risky a tool is, as core describes it. */
export type ToolRisk = 'read' | 'write' | 'destructive';

/** Where a tool call is. */
export type ToolCallStatus =
  | 'running'
  | 'awaiting_approval'
  | 'ok'
  | 'denied'
  | 'expired'
  | 'error'
  | 'stopped';

/** A tool call as a thread shows it. */
export interface ToolCallView {
  id: string;
  /** Core's title of the tool, never one the model wrote. */
  title: string;
  risk: ToolRisk;
  status: ToolCallStatus;
  /** The start of its result or error, for people. */
  summary?: string;
}

const RISK_ICONS = {
  read: EyeIcon,
  write: PencilIcon,
  destructive: TriangleAlertIcon,
};

const STATUS: Record<
  Exclude<ToolCallStatus, 'running' | 'awaiting_approval'>,
  {icon: typeof CheckIcon; label: string; className: string}
> = {
  ok: {icon: CheckIcon, label: 'Done', className: 'text-success'},
  denied: {icon: BanIcon, label: 'Denied', className: 'text-muted-foreground'},
  expired: {
    icon: ClockIcon,
    label: 'Expired',
    className: 'text-muted-foreground',
  },
  error: {icon: XIcon, label: 'Failed', className: 'text-destructive'},
  stopped: {
    icon: SquareIcon,
    label: 'Stopped',
    className: 'text-muted-foreground [&>svg]:size-3',
  },
};

/**
 * A tool call in the thread: what it is, and how it went. While it waits
 * for approval it offers `onReview`, which asks the host to show the call.
 */
function ToolCallCard({
  call,
  onReview,
  reviewing = false,
}: {
  call: ToolCallView;
  onReview?: () => void;
  reviewing?: boolean;
}) {
  const RiskIcon = RISK_ICONS[call.risk] ?? EyeIcon;
  const waiting = call.status === 'awaiting_approval';
  const ended =
    call.status === 'running' || call.status === 'awaiting_approval'
      ? null
      : STATUS[call.status];
  return (
    <div
      className={cn(
        'flex items-center gap-3 rounded-lg border bg-card py-2 pr-2 pl-2.5 shadow-xs motion-enter',
        waiting && 'border-input',
      )}
    >
      <span
        className={cn(
          'flex size-8 shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground [&>svg]:size-4',
          call.risk === 'destructive' && 'bg-destructive/10 text-destructive',
        )}
        title={`Risk: ${call.risk}`}
      >
        <RiskIcon />
      </span>
      <div className="min-w-0 flex-1">
        <p className="truncate font-medium">{call.title}</p>
        {(call.summary || waiting) && (
          <p className="truncate text-[0.8125rem] text-muted-foreground">
            {waiting ? 'Waiting for your approval' : call.summary}
          </p>
        )}
      </div>
      {call.status === 'running' && (
        <Spinner className="mr-2 text-muted-foreground" />
      )}
      {ended && (
        <span
          className={cn(
            'mr-1.5 flex items-center gap-1.5 text-[0.8125rem] [&>svg]:size-4',
            ended.className,
          )}
        >
          <ended.icon />
          {ended.label}
        </span>
      )}
      {waiting && onReview && (
        <Button size="sm" onClick={onReview} disabled={reviewing}>
          {reviewing ? <Spinner /> : <ShieldAlertIcon />}
          Review
        </Button>
      )}
    </div>
  );
}

/**
 * Where the person writes. Enter sends (Shift+Enter, or any key on a touch
 * screen, makes a new line); while a reply is written the button stops it.
 */
function Composer({
  placeholder,
  replying,
  onSend,
  onStop,
  className,
}: {
  placeholder: string;
  replying: boolean;
  onSend: (text: string) => void;
  onStop: () => void;
  className?: string;
}) {
  const [text, setText] = useState('');
  const input = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const area = input.current!;
    area.style.height = 'auto';
    area.style.height = `${Math.min(area.scrollHeight, 200)}px`;
  }, [text]);

  function submit(event?: React.FormEvent) {
    event?.preventDefault();
    if (replying) return onStop();
    const message = text.trim();
    if (!message) return;
    setText('');
    onSend(message);
  }

  return (
    <form
      onSubmit={submit}
      className={cn('px-(--space-page) pb-(--space-page)', className)}
    >
      <div className="mx-auto flex max-w-3xl items-end gap-2 rounded-xl border border-input bg-card py-2 pr-2 pl-4.5 shadow-sm transition-shadow focus-within:shadow-lg">
        <textarea
          ref={input}
          rows={1}
          value={text}
          maxLength={32000}
          placeholder={placeholder}
          aria-label="Message"
          onChange={event => setText(event.target.value)}
          onKeyDown={event => {
            const touch = matchMedia('(pointer: coarse)').matches;
            if (
              event.key === 'Enter' &&
              !event.shiftKey &&
              !event.nativeEvent.isComposing &&
              !touch
            ) {
              event.preventDefault();
              if (!replying) submit();
            }
          }}
          className="max-h-50 min-h-0 flex-1 resize-none bg-transparent py-1.75 text-[0.9375rem] leading-normal outline-none placeholder:text-muted-foreground"
        />
        <Button
          type="submit"
          size="icon"
          aria-label={replying ? 'Stop' : 'Send'}
          disabled={!replying && !text.trim()}
          className="size-9 rounded-full"
        >
          {replying ? (
            <SquareIcon className="fill-current" />
          ) : (
            <ArrowUpIcon className="size-[1.125rem]" />
          )}
        </Button>
      </div>
    </form>
  );
}

export {Composer, Message, MessageList, ToolCallCard, Typing};
