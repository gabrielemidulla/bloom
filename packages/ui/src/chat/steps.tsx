import {
  BanIcon,
  BracesIcon,
  ChevronRightIcon,
  ClockIcon,
  EyeIcon,
  LoaderCircleIcon,
  PencilIcon,
  ShieldQuestionIcon,
  Trash2Icon,
  XIcon,
} from 'lucide-react';
import {useEffect, useState} from 'react';

import {cn} from '../cn';
import {Button} from '../components/button';
import {humanise, Spinner} from '../components/form';
import {Advanced, useAdvanced} from '../mode';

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
  /** The tool's id, e.g. `core.list_modules`, shown in Advanced only. */
  name?: string;
  /** What it was called with. */
  args?: Record<string, unknown>;
  /** The start of its result or error, for people. */
  summary?: string;
  /** What the tool made for people to see: a picture, and where it lives. */
  preview?: {image?: string | null; href?: string | null} | null;
  /** When an approval it waits for runs out, ISO 8601. */
  expiresAt?: string | null;
}

const RISK_ICONS = {read: EyeIcon, write: PencilIcon, destructive: Trash2Icon};

// Verbs whose past tense or -ing form a rule cannot make.
const PAST: Record<string, string> = {
  begin: 'began',
  build: 'built',
  do: 'did',
  draw: 'drew',
  find: 'found',
  get: 'got',
  give: 'gave',
  keep: 'kept',
  make: 'made',
  plan: 'planned',
  put: 'put',
  read: 'read',
  run: 'ran',
  say: 'said',
  see: 'saw',
  send: 'sent',
  set: 'set',
  stop: 'stopped',
  take: 'took',
  tell: 'told',
  think: 'thought',
  write: 'wrote',
};
const GERUND: Record<string, string> = {
  begin: 'beginning',
  get: 'getting',
  plan: 'planning',
  put: 'putting',
  run: 'running',
  see: 'seeing',
  set: 'setting',
  stop: 'stopping',
};

/** "List Modules", as a tool's generated title reads, → "List modules". */
function sentenceCase(title: string): string[] {
  const words = title.trim().split(/\s+/);
  const titled = words.length > 1 && words.every(word => /^[A-Z]/.test(word));
  return titled
    ? [words[0], ...words.slice(1).map(word => word.toLowerCase())]
    : words;
}

function inflect(verb: string, form: 'past' | 'gerund'): string {
  const lower = verb.toLowerCase();
  const known = (form === 'past' ? PAST : GERUND)[lower];
  let made: string;
  if (known) made = known;
  else if (form === 'past') {
    made = lower.endsWith('e')
      ? `${lower}d`
      : /[^aeiou]y$/.test(lower)
        ? `${lower.slice(0, -1)}ied`
        : `${lower}ed`;
  } else {
    made = /[^e]e$/.test(lower) ? `${lower.slice(0, -1)}ing` : `${lower}ing`;
  }
  return made.charAt(0).toUpperCase() + made.slice(1);
}

/** "Create Note" → "Created note" (done) or "Creating note…" (running). */
export function stepSentence(title: string, running: boolean): string {
  const [verb, ...rest] = sentenceCase(title);
  const sentence = [inflect(verb, running ? 'gerund' : 'past'), ...rest];
  return sentence.join(' ') + (running ? '…' : '');
}

/** "Create Note" → "create note", for "Bloom wants to …". */
export function stepIntent(title: string): string {
  const [verb, ...rest] = sentenceCase(title);
  return [verb.toLowerCase(), ...rest].join(' ');
}

const ENDED = {
  denied: {icon: BanIcon, label: 'Denied', className: 'text-muted-foreground'},
  expired: {
    icon: ClockIcon,
    label: 'Expired',
    className: 'text-muted-foreground',
  },
  error: {icon: XIcon, label: 'Failed', className: 'text-destructive'},
} as const;

const MAX_RESULT_LINES = 12;

function parsed(summary: string): unknown {
  try {
    return JSON.parse(summary);
  } catch {
    return undefined;
  }
}

/**
 * A tool's result in a few words: "3 modules: Assistant, Hello, Voice" for
 * "List Modules", "3 items: …" when the title names no plural.
 */
function stepBrief(title: string, summary: string | undefined): string {
  if (!summary) return '';
  const data = parsed(summary);
  if (Array.isArray(data)) {
    if (!data.length) return 'None';
    const names = data
      .map(entry =>
        entry && typeof entry === 'object'
          ? (entry.name ?? entry.title ?? entry.id)
          : entry,
      )
      .filter(name => typeof name === 'string' || typeof name === 'number');
    const last = title.split(' ').at(-1)?.toLowerCase() ?? '';
    const plural = last.endsWith('s') ? last : 'items';
    const noun = data.length === 1 ? plural.slice(0, -1) : plural;
    const count = `${data.length} ${noun}`;
    if (!names.length) return count;
    const shown = names.slice(0, 3).join(', ');
    return `${count}: ${shown}${names.length > 3 ? ', …' : ''}`;
  }
  // A list cut short still names its first entries.
  if (data === undefined && summary.startsWith('[')) {
    const names = [...summary.matchAll(/"(?:name|title)": ?"([^"]+)"/g)];
    return names.length
      ? `${names
          .slice(0, 3)
          .map(match => match[1])
          .join(', ')}, …`
      : '';
  }
  // Records read better in the details.
  if (data !== undefined || summary.startsWith('{')) return '';
  return summary.split('\n')[0];
}

/** A value as people read it: text as it is, anything else as JSON. */
function readable(value: unknown): string {
  if (value === null) return '—';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  return typeof value === 'string' ? value : JSON.stringify(value);
}

/** Its key/value rows; keys in sentence case, `top_k` → "Top k". */
function Pairs({entries}: {entries: Array<[string, unknown]>}) {
  return (
    <dl className="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-4 gap-y-1">
      {entries.map(([key, value], index) => (
        <div key={`${key}-${index}`} className="contents">
          <dt className="truncate text-muted-foreground">{humanise(key)}</dt>
          <dd className="break-words whitespace-pre-wrap">{readable(value)}</dd>
        </div>
      ))}
    </dl>
  );
}

const SCALAR_FIELD =
  /"(\w+)": ?("(?:[^"\\]|\\.)*"|-?\d[\d.]*|true|false|null)/g;

/**
 * What a result says, without its JSON: text as it is, a list as its
 * names, a record as its fields. A result cut short still gives what it
 * holds. Raw JSON is in Advanced.
 */
function readResult(summary: string): {
  fields?: Array<[string, unknown]>;
  text?: string;
} {
  const data = parsed(summary);
  if (Array.isArray(data)) {
    const names = data.map(entry =>
      entry && typeof entry === 'object'
        ? readable(entry.name ?? entry.title ?? entry.id ?? entry)
        : readable(entry),
    );
    return {text: names.join('\n')};
  }
  if (data && typeof data === 'object') {
    return {
      fields: Object.entries(data).filter(
        ([, value]) => value === null || typeof value !== 'object',
      ),
    };
  }
  if (data !== undefined) return {text: readable(data)};
  if (summary.startsWith('[')) {
    const names = [...summary.matchAll(/"(?:name|title)": ?"([^"]+)"/g)];
    return {text: names.map(match => match[1]).join('\n')};
  }
  if (summary.startsWith('{')) {
    return {
      fields: [...summary.matchAll(SCALAR_FIELD)].map(([, key, value]) => [
        key,
        JSON.parse(value),
      ]),
    };
  }
  return {text: summary};
}

function Clipped({text}: {text: string}) {
  const [all, setAll] = useState(false);
  const lines = text.split('\n');
  const long = lines.length > MAX_RESULT_LINES;
  return (
    <div>
      <p className="leading-[1.6] break-words whitespace-pre-wrap text-muted-foreground">
        {(all || !long ? lines : lines.slice(0, MAX_RESULT_LINES)).join('\n')}
      </p>
      {long && !all && (
        <Button
          variant="ghost"
          size="sm"
          className="-ml-3"
          onClick={() => setAll(true)}
        >
          Show all
        </Button>
      )}
    </div>
  );
}

/** Arguments and result as JSON, for Advanced. */
function Raw({call, data}: {call: ToolCallView; data: unknown}) {
  const raw = {arguments: call.args ?? {}, result: data ?? call.summary};
  return (
    <pre className="max-h-80 overflow-auto rounded-md bg-muted p-3 font-mono text-xs leading-[1.6] break-words whitespace-pre-wrap">
      {JSON.stringify(raw, null, 2)}
    </pre>
  );
}

function Details({call}: {call: ToolCallView}) {
  const [raw, setRaw] = useState(false);
  const advanced = useAdvanced();
  // Raw stays open only while Advanced is on.
  const showRaw = raw && advanced;
  const args = Object.entries(call.args ?? {});
  const data = call.summary ? parsed(call.summary) : undefined;
  const {fields, text} = call.summary ? readResult(call.summary) : {};
  return (
    <div className="mt-1 mb-2 ml-7 flex flex-col gap-3 text-[0.8125rem] motion-enter">
      <Advanced>
        <div className="flex items-center gap-3">
          {call.name && (
            <code className="min-w-0 truncate font-mono text-xs text-muted-foreground">
              {call.name}
            </code>
          )}
          <Button
            variant="ghost"
            size="sm"
            aria-pressed={showRaw}
            className="-my-1 ml-auto text-muted-foreground"
            onClick={() => setRaw(value => !value)}
          >
            <BracesIcon />
            Raw
          </Button>
        </div>
      </Advanced>
      {showRaw ? (
        <Raw call={call} data={data} />
      ) : (
        <>
          {args.length > 0 && (
            <div className="flex flex-col gap-1.5">
              <p className="text-xs font-medium text-muted-foreground">
                What it used
              </p>
              <Pairs entries={args} />
            </div>
          )}
          {fields && fields.length > 0 && <Pairs entries={fields} />}
          {text && <Clipped text={text} />}
        </>
      )}
    </div>
  );
}

/**
 * One step the assistant took, on one line: what it did, and what came of
 * it. Clicking it shows what it used and what came of it; in Advanced also
 * the tool's id and the raw JSON.
 */
export function StepRow({
  call,
  onOpen,
  onAskAgain,
}: {
  call: ToolCallView;
  /** Opens a preview's `href`, a dashboard path. */
  onOpen?: (href: string) => void;
  /** Offered on an expired step. */
  onAskAgain?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const running = call.status === 'running';
  const failed = call.status === 'error';
  const ended =
    call.status in ENDED ? ENDED[call.status as keyof typeof ENDED] : null;
  const Icon = RISK_ICONS[call.risk] ?? EyeIcon;
  const image = call.preview?.image;
  const href = call.preview?.href;
  const brief = stepBrief(call.title, call.summary);
  return (
    <div className="motion-enter">
      <div className="flex items-center gap-2">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(value => !value)}
          className="-mx-1.5 flex h-8 min-w-0 flex-1 items-center gap-3 rounded-md px-1.5 text-left transition-colors duration-(--duration-fast) hover:bg-accent/60"
        >
          {running ? (
            <LoaderCircleIcon className="size-4 shrink-0 animate-spin text-muted-foreground" />
          ) : (
            <Icon
              aria-label={`Risk: ${call.risk}`}
              className="size-4 shrink-0 text-muted-foreground"
            />
          )}
          <span className="shrink-0">{stepSentence(call.title, running)}</span>
          {brief && !failed && (
            <span className="min-w-0 truncate text-muted-foreground">
              {brief}
            </span>
          )}
          {ended && (
            <span
              className={cn(
                'ml-auto flex shrink-0 items-center gap-1.5 text-[0.8125rem] [&>svg]:size-3.5',
                ended.className,
              )}
            >
              <ended.icon />
              {ended.label}
            </span>
          )}
        </button>
        {call.status === 'expired' && onAskAgain && (
          <Button variant="ghost" size="sm" onClick={onAskAgain}>
            Ask again
          </Button>
        )}
      </div>
      {failed && call.summary && !open && (
        <p className="ml-7 line-clamp-2 text-[0.8125rem] text-muted-foreground">
          {call.summary}
        </p>
      )}
      {open && <Details call={call} />}
      {image && (
        <div className="mt-1 mb-2 ml-7 w-full max-w-72 overflow-hidden rounded-md border bg-muted">
          {href && onOpen ? (
            <button
              type="button"
              onClick={() => onOpen(href)}
              className="block size-full transition-opacity duration-(--duration-fast) hover:opacity-90"
              aria-label={`Open ${call.title}`}
            >
              <img
                src={image}
                alt={call.summary ?? call.title}
                className="block size-full object-cover"
              />
            </button>
          ) : (
            <img
              src={image}
              alt={call.summary ?? call.title}
              className="block size-full object-cover"
            />
          )}
        </div>
      )}
    </div>
  );
}

/**
 * A turn's steps. Consecutive steps share a rail; more than `limit`
 * finished ones fold into "N steps", and the running one always shows.
 */
export function Steps({
  calls,
  limit = 3,
  onOpen,
  onAskAgain,
}: {
  calls: ToolCallView[];
  /** How many finished steps show before they fold: 3, or 1 on a phone. */
  limit?: number;
  onOpen?: (href: string) => void;
  onAskAgain?: () => void;
}) {
  const [unfolded, setUnfolded] = useState(false);
  const steps = calls.filter(call => call.status !== 'awaiting_approval');
  if (!steps.length) return null;
  const finished = steps.filter(call => call.status !== 'running');
  const folds = finished.length > limit;
  const fold = folds && !unfolded;
  const shown = fold ? steps.filter(call => call.status === 'running') : steps;
  const last = finished.at(-1)!;
  const row = (call: ToolCallView) => (
    <StepRow
      key={call.id}
      call={call}
      onOpen={onOpen}
      onAskAgain={onAskAgain}
    />
  );
  const content = (
    <>
      {folds && (
        <button
          type="button"
          aria-expanded={unfolded}
          onClick={() => setUnfolded(value => !value)}
          className="-mx-1.5 flex h-8 min-w-0 items-center gap-3 rounded-md px-1.5 text-left transition-colors duration-(--duration-fast) hover:bg-accent/60"
        >
          <ChevronRightIcon
            className={cn(
              'size-4 shrink-0 text-muted-foreground transition-transform duration-(--duration-fast) ease-out',
              unfolded && 'rotate-90',
            )}
          />
          <span className="shrink-0">{finished.length} steps</span>
          {fold && (
            <span className="min-w-0 truncate text-muted-foreground">
              {stepSentence(last.title, false)}
            </span>
          )}
        </button>
      )}
      {shown.map(row)}
    </>
  );
  if (steps.length === 1) return content;
  return <div className="flex flex-col border-l pl-2">{content}</div>;
}

function minutesLeft(expiresAt: string): number {
  return Math.max(
    0,
    Math.ceil((new Date(expiresAt).getTime() - Date.now()) / 60_000),
  );
}

/** "expires in 9 min", kept current. */
export function useExpiry(expiresAt: string | null | undefined): string | null {
  const [, tick] = useState(0);
  useEffect(() => {
    if (!expiresAt) return;
    const timer = setInterval(() => tick(value => value + 1), 15_000);
    return () => clearInterval(timer);
  }, [expiresAt]);
  if (!expiresAt) return null;
  const minutes = minutesLeft(expiresAt);
  return minutes <= 1 ? 'expires in a minute' : `expires in ${minutes} min`;
}

/**
 * A step waiting for the person's approval. Only the host may approve, so
 * "Review" asks it to show the call.
 */
export function ApprovalRequest({
  call,
  agent = 'Bloom',
  onReview,
  reviewing = false,
}: {
  call: ToolCallView;
  /** Who asks. */
  agent?: string;
  onReview?: () => void;
  reviewing?: boolean;
}) {
  const expiry = useExpiry(call.expiresAt);
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-xl border bg-card p-4 shadow-xs motion-enter">
      <span className="flex size-9 shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground">
        <ShieldQuestionIcon className="size-4" />
      </span>
      <div className="min-w-0 flex-1">
        <p className="text-[0.9375rem] font-medium">
          {agent} wants to {stepIntent(call.title)}
        </p>
        <p className="text-[0.8125rem] text-muted-foreground">
          Waiting for you{expiry && ` · ${expiry}`}
        </p>
      </div>
      {onReview && (
        <Button
          onClick={onReview}
          disabled={reviewing}
          // On a phone the button goes under the request, full width.
          className="max-sm:w-full"
        >
          {reviewing && <Spinner />}
          Review
        </Button>
      )}
    </div>
  );
}
