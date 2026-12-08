/**
 * A node on the canvas: its sockets, the values set on it, how it is doing
 * in the run, and what it made.
 */

import {
  Button,
  cn,
  copyText,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  Input,
  Progress,
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
  StatusDot,
  Textarea,
  Tooltip,
} from '@bloom/ui';
import {Handle, type NodeProps, Position} from '@xyflow/react';
import {useBloom} from '@bloom/ui/react';
import {
  ArrowUpRightIcon,
  CheckIcon,
  ChevronDownIcon,
  CloudIcon,
  CopyIcon,
  DicesIcon,
  EllipsisIcon,
  MinusIcon,
  PlayIcon,
  PlugIcon,
  PlusIcon,
  Trash2Icon,
  UnplugIcon,
  UploadIcon,
  WorkflowIcon,
} from 'lucide-react';
import {
  type CSSProperties,
  type KeyboardEvent,
  type ReactNode,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';

import type {InputSpec, Link, Node, NodeType, Painter, Preview} from './api';
import {
  connect,
  drawnAspect,
  inputsOf,
  isLink,
  limits,
  loraOffer,
  role as roleOf,
  refusal,
  setInput,
  setPicturesHidden,
  type Socket,
  supported,
  unconvertible,
  type Value,
} from './graph';
import {useLab} from './lab';
import {Picture, Shown} from './picture';
import type {NodeRun, Outputs} from './run';

/** A picture a node made, as a run's outputs hold it. */
type Made = Extract<Outputs[string], {type: 'image'}>;

/** Whether a value is set: neither null nor left out. */
function given<T>(value: T | null | undefined): value is T {
  return value !== null && value !== undefined;
}

/** Optional settings past this many fold under "More settings". */
const FOLD = 6;

/** A socket type's colour, as a `--socket` its marks and wires read. */
export function socketColour(type: Socket): CSSProperties {
  return {'--socket': `var(--socket-${type})`} as CSSProperties;
}

// A socket's colour says what it carries, its shape says it again without
// colour: handles, which never leave one model call, are capsules.
const HANDLE = 'w-4! rounded-full';
const SHAPE: Record<Socket, string> = {
  text: 'rounded-full',
  number: 'rotate-45',
  image: '',
  // An arch: a picture's square, rounded where it is cut out.
  mask: 'rounded-t-full',
  model: HANDLE,
  clip: HANDLE,
  vae: HANDLE,
  conditioning: HANDLE,
  latent: HANDLE,
};

/** A socket's mark off the canvas: in the legend and a step's from-line. */
export function SocketMark({type}: {type: Socket}) {
  return (
    <span
      aria-hidden
      data-socket={type}
      style={socketColour(type)}
      className={cn(
        'inline-block size-2.5 shrink-0 bg-(--socket)',
        SHAPE[type],
      )}
    />
  );
}

function Socket({
  kind,
  name,
  type,
  label,
  connected,
  top,
}: {
  kind: 'target' | 'source';
  name: string;
  type: Socket;
  label: string;
  connected: boolean;
  /** Beside a label above its control, rather than the row's middle. */
  top?: boolean;
}) {
  // The mark is drawn inside the handle: a turned handle would turn React
  // Flow's centring with it, off the node's edge.
  return (
    <Handle
      type={kind}
      id={name}
      position={kind === 'target' ? Position.Left : Position.Right}
      aria-label={label}
      data-socket={type}
      style={socketColour(type)}
      className={cn(
        'size-3! border-0! bg-transparent!',
        SHAPE[type] === HANDLE && 'w-4!',
        top && 'top-3.5!',
      )}
    >
      <span
        aria-hidden
        className={cn(
          'pointer-events-none absolute inset-0 border-2 border-(--socket) transition-colors duration-(--duration-fast)',
          connected ? 'bg-(--socket)' : 'bg-card',
          SHAPE[type],
        )}
      />
    </Handle>
  );
}

// Shown on hover and focus where a pointer can hover; always on touch.
const QUIET =
  'opacity-0 group-hover/row:opacity-100 focus-visible:opacity-100 pointer-coarse:opacity-100 aria-expanded:opacity-100';

/**
 * The keyboard's and the finger's way to connect an input: the outputs
 * that may feed it, by node.
 */
function ConnectMenu({
  node,
  input,
  quiet,
}: {
  node: string;
  input: InputSpec;
  quiet: boolean;
}) {
  const {doc, types, change} = useLab();
  const choices = Object.entries(doc.nodes ?? {}).flatMap(([id, other]) =>
    (types.get(other.type)?.outputs ?? [])
      .filter(
        output =>
          refusal(doc, types, {
            from: id,
            output: output.name,
            to: node,
            input: input.name,
          }) === null,
      )
      .map(output => ({id, output, title: types.get(other.type)?.title})),
  );
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={`Connect ${input.label}`}
          className={cn('nodrag -my-1 shrink-0', quiet && QUIET)}
        >
          <PlugIcon />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        <DropdownMenuLabel>Take {input.label} from</DropdownMenuLabel>
        {choices.length === 0 ? (
          <DropdownMenuItem disabled>Nothing fits here yet</DropdownMenuItem>
        ) : (
          choices.map(({id, output, title}) => (
            <DropdownMenuItem
              key={`${id}.${output.name}`}
              onSelect={() =>
                change(now =>
                  connect(now, {
                    from: id,
                    output: output.name,
                    to: node,
                    input: input.name,
                  }),
                )
              }
            >
              <SocketMark type={output.type} />
              <span className="truncate">
                {title} · {output.label}
              </span>
              <span className="ml-auto pl-4 font-mono text-caption text-muted-foreground">
                {id}
              </span>
            </DropdownMenuItem>
          ))
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

const DEFAULT = '__default';

/** The control that sets an input on the node. */
function Field({
  node,
  input,
  value,
  invalid,
  painter,
  id,
}: {
  node: string;
  input: InputSpec;
  value: Value | undefined;
  invalid: boolean;
  painter: Painter | null;
  id: string;
}) {
  const {change, upload} = useLab();
  const field = input.field!;
  const key = `${node}.${input.name}`;
  const set = (next: Value | undefined) =>
    change(doc => setInput(doc, node, input.name, next), key);
  const file = useRef<HTMLInputElement>(null);

  if (field.kind === 'choice') {
    const choices =
      field.choices && field.choices.length > 0
        ? field.choices
        : (
            (input.feature === 'sampler'
              ? painter?.samplers
              : painter?.schedulers) ?? []
          ).map(each => ({value: each, label: each}));
    const chosen = typeof value === 'string' ? value : DEFAULT;
    return (
      <Select
        value={chosen}
        onValueChange={next => set(next === DEFAULT ? undefined : next)}
      >
        <SelectTrigger
          id={id}
          className="nodrag h-8 w-36 shrink-0 rounded-md px-2.5 text-label"
          aria-invalid={invalid}
        >
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={DEFAULT}>
            {given(field.default)
              ? choices.find(each => each.value === field.default)?.label
              : 'Model’s own'}
          </SelectItem>
          {choices
            .filter(each => each.value !== field.default)
            .map(each => (
              <SelectItem key={each.value} value={each.value}>
                {each.label}
              </SelectItem>
            ))}
        </SelectContent>
      </Select>
    );
  }
  if (field.kind === 'lora') {
    return (
      <LoraField
        node={node}
        input={input}
        value={value}
        invalid={invalid}
        id={id}
      />
    );
  }
  if (field.kind === 'picture') {
    return (
      <div className="flex basis-full flex-col gap-2">
        {typeof value === 'string' && (
          <Picture
            id={value}
            alt="The picture given"
            className="aspect-square w-full rounded-(--radius-item) bg-muted"
          />
        )}
        <input
          ref={file}
          type="file"
          accept="image/png,image/jpeg,image/webp"
          className="hidden"
          onChange={event => {
            const picked = event.target.files?.[0];
            if (picked) upload(node, input.name, picked);
            event.target.value = '';
          }}
        />
        <Button
          id={id}
          variant="secondary"
          size="sm"
          className="nodrag"
          aria-invalid={invalid}
          onClick={() => file.current?.click()}
        >
          <UploadIcon />
          {value ? 'Choose another' : 'Choose a picture'}
        </Button>
      </div>
    );
  }
  if (field.kind === 'number') {
    return (
      <NumberField
        id={id}
        node={node}
        input={input}
        painter={painter}
        value={typeof value === 'number' ? value : undefined}
        invalid={invalid}
        onChange={set}
      />
    );
  }
  const text = typeof value === 'string' ? value : '';
  const long = field.kind === 'long_text';
  const Control = long ? Textarea : Input;
  return (
    <Control
      id={id}
      value={text}
      placeholder={field.placeholder ?? undefined}
      maxLength={field.max_length ?? undefined}
      aria-invalid={invalid}
      className={cn(
        'nodrag nowheel',
        long ? 'min-h-16 basis-full resize-y py-2' : 'h-8 w-36 px-2.5',
      )}
      onChange={event => set(event.target.value)}
    />
  );
}

/** How far a stepper's − and + move a number. */
function stepOf(input: InputSpec, maximum: number | undefined): number {
  if (input.field?.integer) return 1;
  // A LoRA's strength is tuned around 1, as a denoise is below it.
  const fine =
    (given(maximum) && maximum <= 1) || input.name.startsWith('strength_');
  return fine ? 0.05 : 0.5;
}

// Where an admin adds LoRAs to the library.
const FIND_LORAS = '/models?tab=find';

/** A sentence in place of a control. */
function Note({children, alert}: {children: ReactNode; alert?: boolean}) {
  return (
    <p
      role={alert ? 'alert' : undefined}
      className={cn(
        'basis-full text-caption text-pretty',
        alert ? 'text-destructive' : 'text-muted-foreground',
      )}
    >
      {children}
    </p>
  );
}

/** A trigger word: a click copies it, to paste into a prompt. */
function TriggerWord({word}: {word: string}) {
  const bloom = useBloom();
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(timer);
  }, [copied]);
  return (
    <button
      type="button"
      aria-label={copied ? `Copied “${word}”` : `Copy “${word}”`}
      title="Copy, to paste into a prompt"
      className="nodrag inline-flex h-7 max-w-full items-center gap-1.5 rounded-full border bg-background px-2.5 font-mono text-caption transition-colors duration-(--duration-fast) ease-out hover:bg-accent [&_svg]:size-3 [&_svg]:shrink-0 [&_svg]:text-muted-foreground"
      onClick={() =>
        copyText(word).then(
          () => setCopied(true),
          () =>
            bloom.toast(
              'The page may not copy here. Select the word and copy it.',
              'error',
            ),
        )
      }
    >
      <span className="truncate">{word}</span>
      {copied ? <CheckIcon /> : <CopyIcon />}
    </button>
  );
}

/**
 * A Load LoRA's choice among the library's LoRAs that the painter's model
 * takes, by name, with the chosen one's trigger words; or, when it can
 * take none, a sentence that says why and where to find some.
 */
function LoraField({
  node,
  input,
  value,
  invalid,
  id,
}: {
  node: string;
  input: InputSpec;
  value: Value | undefined;
  invalid: boolean;
  id: string;
}) {
  const {loras, change} = useLab();
  const bloom = useBloom();
  // Listed in a moment: nothing yet rather than a sentence that changes.
  if (loras === undefined) return null;
  if (loras === null) {
    return (
      <Note>
        The library’s LoRAs could not be listed. Reload the page to try again.
      </Note>
    );
  }
  const offer = loraOffer(loras, value);
  if (offer.kind === 'unsupported') {
    return <Note>The Lab’s image model takes no LoRAs. {offer.why}</Note>;
  }
  const {chosen, missing} = offer;
  // Only an admin fills the library.
  const admin = bloom.user.role === 'admin';
  const find = (label: string) =>
    admin && (
      <Button
        variant="link"
        size="sm"
        className="nodrag h-auto self-start px-0 text-caption text-muted-foreground hover:text-foreground"
        onClick={() => bloom.navigate(FIND_LORAS, {host: true})}
      >
        {label}
        <ArrowUpRightIcon />
      </Button>
    );
  const family = loras.family_name ? `${loras.family_name} ` : '';
  if (offer.loras.length === 0 && !missing) {
    return (
      <div className="flex basis-full flex-col gap-1">
        <Note>
          The library has no {family}LoRAs yet.
          {!admin && ' An admin adds them in Models › Find.'}
        </Note>
        {find('Find LoRAs')}
      </div>
    );
  }
  return (
    <div className="flex basis-full flex-col gap-2">
      <Select
        value={chosen?.id ?? missing ?? ''}
        onValueChange={next =>
          change(
            doc => setInput(doc, node, input.name, next),
            `${node}.${input.name}`,
          )
        }
      >
        <SelectTrigger
          id={id}
          className="nodrag h-8 w-full rounded-md px-2.5 text-label aria-invalid:border-destructive"
          aria-invalid={invalid || missing !== null}
        >
          <SelectValue placeholder="Choose a LoRA" />
        </SelectTrigger>
        <SelectContent>
          {missing && (
            <SelectItem value={missing} disabled>
              {missing} (missing)
            </SelectItem>
          )}
          <SelectGroup>
            {/* Only these fit the painter's model: say which family. */}
            <SelectLabel>{family}LoRAs in the library</SelectLabel>
            {offer.loras.map(each => (
              <SelectItem key={each.id} value={each.id}>
                {each.name}
              </SelectItem>
            ))}
          </SelectGroup>
        </SelectContent>
      </Select>
      {missing && (
        <Note alert>
          “{missing}” is no longer in the library. Choose another
          {admin ? ', or add it again in Models › Find.' : '.'}
        </Note>
      )}
      {chosen &&
        (chosen.trained_words.length > 0 ? (
          <div
            role="group"
            aria-label="Trigger words"
            className="flex flex-col gap-1.5"
          >
            <p className="text-caption text-muted-foreground">
              Put one in the prompt to call it up:
            </p>
            <div className="flex flex-wrap gap-1.5">
              {chosen.trained_words.map(word => (
                <TriggerWord key={word} word={word} />
              ))}
            </div>
          </div>
        ) : (
          <Note>It has no trigger words: it works on any prompt.</Note>
        ))}
      {find('Find more LoRAs')}
    </div>
  );
}

/**
 * A number, kept as typed while it is not one yet (`-`, `1.`, out of
 * range): only a number in range is saved. A model's setting takes the
 * range its model declares. Most step with − and + or the arrow keys; a
 * seed instead is new at each run until one is kept.
 */
function NumberField({
  id,
  node,
  input,
  painter,
  value,
  invalid,
  onChange,
}: {
  id: string;
  node: string;
  input: InputSpec;
  painter: Painter | null;
  value: number | undefined;
  invalid: boolean;
  onChange: (value: number | undefined) => void;
}) {
  const lab = useLab();
  const field = input.field!;
  const integer = field.integer ?? false;
  const {minimum, maximum} = limits(input, painter);
  const [text, setText] = useState(value === undefined ? '' : String(value));
  useEffect(() => {
    setText(now =>
      Number(now) === value && now !== '' ? now : (value?.toString() ?? ''),
    );
  }, [value]);
  const fits = (number: number) =>
    Number.isFinite(number) &&
    (!integer || Number.isInteger(number)) &&
    !(given(minimum) && number < minimum) &&
    !(given(maximum) && number > maximum);
  const wrong = text !== '' && !fits(Number(text));
  const whole = integer ? ', whole' : '';
  const range =
    given(minimum) && given(maximum)
      ? `From ${minimum} to ${maximum}${whole}.`
      : given(minimum)
        ? `At least ${minimum}${whole}.`
        : integer
          ? 'A whole number.'
          : 'A number.';

  const seed = input.name === 'seed';
  const step = stepOf(input, maximum);
  const by = (times: number) => {
    const start = typeof field.default === 'number' ? field.default : null;
    const from = value ?? start ?? minimum ?? 0;
    // Rounded to the step, so 0.1 + 0.05 is not 0.15000000000000002.
    let next = Number((from + times * step).toFixed(2));
    if (given(minimum)) next = Math.max(minimum, next);
    if (given(maximum)) next = Math.min(maximum, next);
    onChange(next);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (seed || !['ArrowUp', 'ArrowDown'].includes(event.key)) return;
    event.preventDefault();
    by(event.key === 'ArrowUp' ? 1 : -1);
  };
  const last = lab.run?.nodes[node]?.outputs?.seed;
  const fresh = value === undefined;
  const stepper = (label: string, times: number, Icon: typeof PlusIcon) => (
    <button
      type="button"
      tabIndex={-1}
      aria-label={`${label} ${input.label}`}
      className="flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground [&_svg]:size-3.5"
      onClick={() => by(times)}
    >
      <Icon />
    </button>
  );
  return (
    <>
      <div
        className={cn(
          'flex h-8 w-36 shrink-0 items-center rounded-md border border-input bg-background px-0.5 shadow-xs transition-colors focus-within:border-foreground hover:border-foreground/30',
          (invalid || wrong) && 'border-destructive',
        )}
      >
        {!seed && stepper('Less', -1, MinusIcon)}
        <input
          id={id}
          role={seed ? undefined : 'spinbutton'}
          aria-valuenow={seed ? undefined : value}
          aria-valuemin={seed ? undefined : minimum}
          aria-valuemax={seed ? undefined : maximum}
          inputMode={integer ? 'numeric' : 'decimal'}
          value={text}
          placeholder={
            field.placeholder ??
            (given(field.default) ? String(field.default) : undefined)
          }
          aria-invalid={invalid || wrong}
          aria-describedby={wrong ? `${id}-range` : undefined}
          className={cn(
            'nodrag h-full min-w-0 flex-1 bg-transparent text-label tabular-nums outline-none placeholder:text-muted-foreground',
            seed ? 'pl-2' : 'text-center',
          )}
          onKeyDown={onKeyDown}
          onChange={event => {
            const next = event.target.value.trim();
            setText(next);
            if (next === '') onChange(undefined);
            else if (fits(Number(next))) onChange(Number(next));
          }}
        />
        {seed ? (
          <button
            type="button"
            aria-pressed={fresh}
            aria-label="New seed each run"
            title={
              fresh ? 'New each run' : 'Kept: press for a new one each run'
            }
            className={cn(
              'nodrag flex size-7 shrink-0 items-center justify-center rounded-md transition-colors hover:bg-accent [&_svg]:size-3.5',
              fresh ? 'text-foreground' : 'text-muted-foreground',
            )}
            onClick={() =>
              onChange(
                fresh
                  ? last?.type === 'number'
                    ? last.value
                    : Math.floor(Math.random() * ((maximum ?? 0) + 1))
                  : undefined,
              )
            }
          >
            <DicesIcon />
          </button>
        ) : (
          stepper('More', 1, PlusIcon)
        )}
      </div>
      {wrong && (
        <p
          id={`${id}-range`}
          className="basis-full text-right text-caption text-destructive"
        >
          {range}
        </p>
      )}
    </>
  );
}

/** Where a wired input on a step of the list takes its value from. */
function From({link}: {link: Link}) {
  const {doc, types} = useLab();
  const source = types.get(doc.nodes?.[link.from]?.type ?? '');
  const output = source?.outputs?.find(each => each.name === link.output);
  // Two CLIP Text Encodes, or Pictures, are told apart by what they are
  // for, first, as their headers tell them apart.
  const side = roleOf(doc, link.from);
  const said =
    (source?.title ?? 'A missing node') +
    (side ? ` (${ROLE[side].label})` : '') +
    (output ? ` · ${output.label}` : '');
  return (
    <span className="flex min-w-0 flex-1 items-center justify-end gap-1.5 text-caption text-muted-foreground">
      {output && <SocketMark type={output.type} />}
      <span className="truncate" title={said}>
        {said}
      </span>
    </span>
  );
}

/**
 * One input: wired, a row with its socket and label; else its control
 * beside its label, or under it for long text and pictures.
 */
function InputRow({
  node,
  data,
  input,
  invalid,
  sockets,
  stacked,
}: {
  node: string;
  data: Node;
  input: InputSpec;
  invalid: boolean;
  sockets: boolean;
  /** Its control under its label, as in a node that picks a LoRA. */
  stacked: boolean;
}) {
  const {painter, change} = useLab();
  const id = useId();
  const value = data.inputs?.[input.name];
  const link = isLink(value) ? value : null;
  const wide =
    !link &&
    (stacked ||
      input.field?.kind === 'long_text' ||
      input.field?.kind === 'picture' ||
      input.field?.kind === 'lora');
  let end: ReactNode = null;
  if (link) {
    end = (
      <>
        {!sockets && <From link={link} />}
        <Button
          variant="ghost"
          size="icon-sm"
          className={cn('nodrag -my-1 shrink-0', sockets && QUIET)}
          aria-label={`Disconnect ${input.label}`}
          onClick={() =>
            change(doc => setInput(doc, node, input.name, undefined))
          }
        >
          <UnplugIcon />
        </Button>
      </>
    );
  } else if (input.field) {
    end = (
      <>
        {input.type && <ConnectMenu node={node} input={input} quiet />}
        {stacked ? (
          <div className="flex basis-full flex-wrap gap-y-1.5">
            <Field
              node={node}
              input={input}
              value={value}
              invalid={invalid}
              painter={painter}
              id={id}
            />
          </div>
        ) : (
          <Field
            node={node}
            input={input}
            value={value}
            invalid={invalid}
            painter={painter}
            id={id}
          />
        )}
      </>
    );
  } else if (input.type) {
    end = <ConnectMenu node={node} input={input} quiet={sockets} />;
  }
  return (
    <div
      data-wired={link ? '' : undefined}
      className={cn(
        'group/row relative flex min-h-9 items-center gap-x-2 gap-y-1.5 px-4 py-0.5',
        !link && 'flex-wrap',
        wide && 'py-1.5',
      )}
    >
      {sockets && input.type && (
        <Socket
          kind="target"
          name={input.name}
          type={input.type}
          label={`${input.label} in`}
          connected={link !== null}
          top={wide}
        />
      )}
      <label
        htmlFor={input.field && !link ? id : undefined}
        className={cn(
          'min-w-0 flex-1 text-caption',
          // Beside a control, a long label takes a second line rather than
          // losing its end.
          link
            ? 'truncate text-foreground'
            : 'line-clamp-2 text-muted-foreground',
          // The label is the row's; where it comes from gives way first.
          link && !sockets && 'flex-none',
          invalid && 'text-destructive',
        )}
      >
        {input.label}
        {input.required && <span className="sr-only"> (needed)</span>}
      </label>
      {end}
    </div>
  );
}

function Status({run, type}: {run: NodeRun | undefined; type: NodeType}) {
  switch (run?.state) {
    case 'running':
      return <StatusDot state="progress" label="Running" />;
    case 'waiting':
      return <StatusDot state="pending" label="Waiting for the model" />;
    case 'cached':
      return <StatusDot state="off" label="Reused" />;
    case 'failed':
      return <StatusDot state="failed" label="Failed" />;
    case 'skipped': {
      // Said once, on the pill: a skipped node does not grow.
      const why = type.folded
        ? 'Not run: the picture it is part of was not drawn.'
        : 'Not run: a node it takes from did not finish.';
      return (
        <Tooltip label={why}>
          <span tabIndex={0} className="nodrag rounded-full">
            <StatusDot state="off" label="Skipped" />
            <span className="sr-only">. {why}</span>
          </span>
        </Tooltip>
      );
    }
    case 'cancelled':
      return <StatusDot state="off" label="Stopped" />;
    default:
      return null;
  }
}

// Nodes that sample a picture, and preview it while they do.
const SAMPLING = new Set(['sd.sampler', 'model.generate_image']);

/** A picture a node shows under itself. */
interface Framed {
  /** Which of its outputs, or `preview`. */
  name: string;
  label: string;
  /** What it is, for people: `picture` or `mask`. */
  kind: string;
  picture?: Made;
  preview?: Preview;
}

/**
 * The pictures a node shows of a run: those it made, or the latest preview
 * of the one it samples. A node that loads a picture shows it in its field
 * instead, and a Preview the picture it is given.
 */
function framed(
  type: NodeType,
  data: Node,
  run: NodeRun,
  made: (link: Link) => Made | undefined,
): Framed[] {
  if (type.inputs?.some(input => input.field?.kind === 'picture')) return [];
  const outputs = {...run.outputs};
  const shown = data.inputs?.images;
  if (type.type.endsWith('.preview_image') && isLink(shown)) {
    const picture = made(shown);
    if (picture) outputs.images = picture;
  }
  const pictures = Object.entries(outputs).flatMap(([name, output]) => {
    if (output.type !== 'image') return [];
    const spec = type.outputs?.find(each => each.name === name);
    const kind = spec?.type === 'mask' ? 'mask' : 'picture';
    return [{name, label: spec?.label ?? 'Picture', kind, picture: output}];
  });
  if (pictures.length > 0) return pictures;
  return run.preview
    ? [
        {
          name: 'preview',
          label: 'Preview',
          kind: 'picture',
          preview: run.preview,
        },
      ]
    : [];
}

/**
 * What a node shows under its fields: the pictures it made, or the one it
 * samples coming along, at the node's width with its proportions. A node
 * that showed one keeps it through the next run, dimmed, until it shows
 * anew or settles, so the canvas does not jump; a new picture comes in
 * over what was there. A chevron folds them away, saved with the workflow.
 */
function Pictures({
  node,
  type,
  data,
  run,
}: {
  node: string;
  type: NodeType;
  data: Node;
  run: NodeRun | undefined;
}) {
  const lab = useLab();
  const id = useId();
  const made = (link: Link) => {
    const output = lab.run?.nodes[link.from]?.outputs?.[link.output];
    return output?.type === 'image' ? output : undefined;
  };
  const before = lab.run?.before[node];
  const now = run ? framed(type, data, run, made) : [];
  const settled = run && run.state !== 'running' && run.state !== 'waiting';
  const stale = now.length === 0 && !settled && before !== undefined;
  const frames = stale ? framed(type, data, before, made) : now;
  if (frames.length === 0) return null;
  // What each frame showed before, for its new picture to come in over.
  const under = before ? framed(type, data, before, made) : [];

  const aspect = SAMPLING.has(type.type)
    ? drawnAspect(lab.doc, node, lab.types, made)
    : 1;
  const hidden = data.ui?.pictures_hidden === true;
  const [first] = frames;
  const title = frames.map(each => each.label).join(' and ');
  const detail = stale
    ? 'Last run'
    : first.preview
      ? `Step ${first.preview.step} of ${first.preview.total_steps}`
      : first.picture && frames.length === 1
        ? `${first.picture.width} × ${first.picture.height}`
        : null;
  const frame = (each: Framed, index: number) => {
    const {picture, preview} = each;
    const was = under[index]?.picture;
    const sampled = preview ?? run?.preview ?? under[index]?.preview;
    // One keyed list, so each layer is kept as the frame changes: a new
    // picture comes in over the preview, or the last run's, never a blank.
    const layers = [];
    if (sampled) {
      layers.push(
        <Shown
          key="preview"
          src={sampled.data}
          alt={
            preview
              ? `Preview of “${node}”, step ${preview.step} of ${preview.total_steps}`
              : ''
          }
          className="object-contain"
        />,
      );
    }
    if (was && was.id !== picture?.id) {
      layers.push(<Picture key={was.id} id={was.id} alt="" quiet />);
    }
    if (picture) {
      layers.push(
        <Picture key={picture.id} id={picture.id} alt="" quiet />,
        <button
          key="open"
          type="button"
          className="nodrag"
          aria-label={`Open the ${each.kind} of “${node}”, ${picture.width} × ${picture.height}`}
          onClick={() => lab.view(picture.id)}
        />,
      );
    }
    return (
      <div
        key={index}
        style={{
          aspectRatio: picture ? picture.width / picture.height : aspect,
        }}
        className="grid max-h-64 w-full overflow-hidden rounded-(--radius-item) bg-muted *:col-start-1 *:row-start-1 *:size-full"
      >
        {layers}
      </div>
    );
  };

  return (
    <section
      aria-label={`Pictures of “${node}”`}
      className="flex flex-col gap-2"
    >
      <div className="-my-1 flex min-h-7 items-center gap-2 text-caption text-muted-foreground">
        <span className="font-medium text-foreground">{title}</span>
        {detail && <span className="min-w-0 flex-1 truncate">{detail}</span>}
        <Button
          variant="ghost"
          size="icon-sm"
          className="nodrag ml-auto"
          aria-expanded={!hidden}
          aria-controls={id}
          aria-label={`${hidden ? 'Show' : 'Hide'} the pictures of “${node}”`}
          onClick={() => lab.keep(doc => setPicturesHidden(doc, node, !hidden))}
        >
          <ChevronDownIcon
            className={cn(
              'transition-transform duration-(--duration-fast) ease-out',
              hidden && '-rotate-90',
            )}
          />
        </Button>
      </div>
      <div
        id={id}
        hidden={hidden}
        className={cn(
          'flex flex-col gap-2 transition-opacity duration-(--duration-fast) ease-out',
          stale && 'opacity-50',
        )}
      >
        {!hidden && frames.map(frame)}
      </div>
    </section>
  );
}

/** What the node made in the run, or is making. */
function Made({
  node,
  type,
  data,
  run,
}: {
  node: string;
  type: NodeType;
  data: Node;
  run: NodeRun | undefined;
}) {
  const lab = useLab();
  const pictures = <Pictures node={node} type={type} data={data} run={run} />;
  if (!run) {
    return (
      <div className="flex flex-col gap-2 border-t px-4 py-3 empty:hidden">
        {pictures}
      </div>
    );
  }
  const outputs = {...run.outputs};
  const text =
    run.state === 'running'
      ? run.text
      : type.type === 'model.chat' || type.type === 'lab.template'
        ? outputs.text?.type === 'text' && outputs.text.value
        : null;
  const drawn =
    type.type === 'lab.seed' &&
    !given(data.inputs?.seed) &&
    outputs.seed?.type === 'number'
      ? outputs.seed.value
      : null;
  // Generate image and KSampler alike say the seed they drew.
  const seed =
    (type.type === 'model.generate_image' || type.type === 'sd.sampler') &&
    outputs.seed?.type === 'number'
      ? outputs.seed.value
      : null;
  const kept = data.inputs?.seed === seed;
  return (
    <div className="flex flex-col gap-2 border-t px-4 py-3 empty:hidden">
      {run.state === 'running' && given(run.progress) && (
        <Progress value={run.progress} label={`Progress of “${node}”`} />
      )}
      {text && (
        <p className="nodrag nowheel max-h-48 cursor-text overflow-y-auto text-caption whitespace-pre-wrap select-text">
          {text}
        </p>
      )}
      {drawn !== null && (
        <p className="text-caption text-muted-foreground">
          This run: <span className="font-mono">{drawn}</span>
        </p>
      )}
      {pictures}
      {seed !== null && (
        <p className="flex min-h-7 items-center gap-2 text-caption text-muted-foreground">
          <span>
            Seed <span className="font-mono">{seed}</span>
          </span>
          {!kept && (
            <Button
              variant="ghost"
              size="sm"
              className="nodrag -my-1 h-7 px-2"
              aria-label={`Keep seed ${seed}`}
              onClick={() =>
                lab.change(doc => setInput(doc, node, 'seed', seed))
              }
            >
              Keep
            </Button>
          )}
        </p>
      )}
      {run.notes?.map(note => (
        <p key={note} className="text-caption text-muted-foreground">
          {note}
        </p>
      ))}
      {run.state === 'failed' && run.error && (
        <p role="alert" className="text-caption text-destructive">
          {run.error.detail}
        </p>
      )}
    </div>
  );
}

// A prompt's header says which side of a KSampler it is on; a Picture's,
// that it is a mask.
const ROLE = {
  positive: {label: 'Positive', tint: 'bg-node-positive'},
  negative: {label: 'Negative', tint: 'bg-node-negative'},
  mask: {label: 'Mask', tint: 'bg-muted'},
};

/**
 * A node: on the canvas with its sockets, or as a step of the phone's list
 * without them, where each wired input says where it takes from.
 */
export function NodeCard({
  id,
  selected = false,
  sockets = true,
}: {
  id: NodeProps['id'];
  selected?: NodeProps['selected'];
  sockets?: boolean;
}) {
  const lab = useLab();
  const [more, setMore] = useState(false);
  const data = lab.doc.nodes?.[id];
  const type = data && lab.types.get(data.type);
  if (!data || !type) return null;
  const run = lab.run?.nodes[id];
  const problems = lab.problems[id] ?? [];
  // Of sockets alike (the reference pictures), the set ones and one more.
  const offered = new Set<string>();
  const all = inputsOf(data, type).filter(input => {
    const set = given(data.inputs?.[input.name]);
    if (set) return true;
    if (!supported(input, lab.painter)) return false;
    if (input.field || !input.feature) return true;
    if (offered.has(input.feature)) return false;
    offered.add(input.feature);
    return true;
  });
  const folding =
    all.filter(input => !input.required && input.field).length > FOLD;
  const tucked = (input: InputSpec) =>
    folding &&
    !input.required &&
    given(input.field) &&
    !given(data.inputs?.[input.name]);
  const shown = all.filter(input => more || !tucked(input));
  // On the canvas the first inputs, plain sockets, share their rows with
  // the outputs, as ComfyUI draws them: in on the left, out on the right.
  const outputs = sockets ? (type.outputs ?? []) : [];
  let beside = 0;
  while (sockets && beside < shown.length && !shown[beside].field) beside++;
  const rest = shown.length > beside || folding;
  // A LoRA's strengths, "Model strength" and "CLIP strength", are too
  // long to sit beside their controls: like its picker, each goes under
  // its label, and the node reads as one column.
  const stacked = all.some(input => input.field?.kind === 'lora');
  const inputRow = (input: InputSpec) => (
    <InputRow
      key={input.name}
      node={id}
      data={data}
      input={input}
      invalid={problems.some(problem => problem.input === input.name)}
      sockets={sockets}
      stacked={stacked && Boolean(input.field)}
    />
  );
  const convertible = type.type === 'model.generate_image';
  const why = convertible ? unconvertible(lab.doc, id) : null;
  const hidden = all.length - shown.length;
  const linked = new Set(
    Object.values(lab.doc.nodes ?? {}).flatMap(other =>
      Object.values(other.inputs ?? {}).flatMap(value =>
        isLink(value) && value.from === id ? [value.output] : [],
      ),
    ),
  );
  const side = roleOf(lab.doc, id);
  const role = side ? ROLE[side] : null;

  return (
    <div
      className={cn(
        'rounded-(--radius-card) border bg-card text-card-foreground shadow-(--shadow-raised) transition-colors duration-(--duration-fast) ease-out',
        sockets ? 'w-72' : 'w-full',
        (selected || run?.state === 'running' || run?.state === 'waiting') &&
          'border-input',
        (run?.state === 'failed' || problems.length > 0) &&
          'border-destructive',
      )}
    >
      {/* Inside the card's border, so its corners are the border's less. */}
      <header
        className={cn(
          'flex items-center gap-2 rounded-t-[calc(var(--radius-card)-1px)] border-b py-1.5 pr-1.5 pl-4',
          role?.tint ?? 'bg-muted',
        )}
      >
        <h3 className="min-w-0 flex-1 truncate font-medium">
          {type.title}
          {role && (
            <span className="ml-2 text-caption font-normal text-muted-foreground">
              {role.label}
            </span>
          )}
        </h3>
        <Status run={run} type={type} />
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              variant="ghost"
              size="icon-sm"
              className="nodrag"
              aria-label={`More for “${id}”`}
            >
              <EllipsisIcon />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            {/* Its id, which links and the run's log name it by. */}
            <DropdownMenuLabel className="font-mono text-caption font-normal text-muted-foreground">
              {id}
            </DropdownMenuLabel>
            <DropdownMenuSeparator />
            {/* It runs in the call of the VAE Decode it feeds. */}
            {!type.folded && (
              <DropdownMenuItem onSelect={() => lab.runTo(id)}>
                <PlayIcon />
                Run to here
              </DropdownMenuItem>
            )}
            {convertible && (
              <DropdownMenuItem
                disabled={why !== null}
                onSelect={() => lab.convert(id)}
              >
                <WorkflowIcon />
                <span className="flex flex-col">
                  Convert to nodes
                  {why && (
                    <span className="max-w-56 text-caption text-muted-foreground">
                      {why}
                    </span>
                  )}
                </span>
              </DropdownMenuItem>
            )}
            <DropdownMenuItem onSelect={() => lab.duplicate(id)}>
              <CopyIcon />
              Duplicate
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              variant="destructive"
              onSelect={() => lab.remove(id)}
            >
              <Trash2Icon />
              Delete
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </header>
      {type.type === 'sd.load_checkpoint' && (
        <p className="flex items-center gap-1.5 px-4 pt-2.5 pb-1 text-caption text-muted-foreground">
          {lab.painter ? (
            <>
              <span className="truncate">
                {lab.painter.model_name ?? lab.painter.model}
              </span>
              {/* Named, as in Images: a worker's model may share its name
                  with one on this machine. */}
              {lab.painter.provider && (
                <>
                  <span className="truncate">· {lab.painter.provider}</span>
                  <CloudIcon
                    role="img"
                    aria-label="Leaves this machine"
                    className="size-3.5 shrink-0"
                  />
                </>
              )}
            </>
          ) : (
            'No image model serves the Lab yet.'
          )}
        </p>
      )}
      {outputs.length + beside > 0 && (
        <div className={cn('flex pt-1.5', rest || 'pb-1.5')}>
          <div className="flex min-w-0 flex-1 flex-col">
            {shown.slice(0, beside).map(inputRow)}
          </div>
          <div className="flex shrink-0 flex-col">
            {outputs.map(output => (
              <div
                key={output.name}
                className="relative flex min-h-9 items-center justify-end px-4 text-caption"
              >
                {output.label}
                <Socket
                  kind="source"
                  name={output.name}
                  type={output.type}
                  label={`${output.label} out`}
                  connected={linked.has(output.name)}
                />
              </div>
            ))}
          </div>
        </div>
      )}
      {rest && (
        <div className="flex flex-col py-1.5">
          {shown.slice(beside).map(inputRow)}
          {folding && (
            <button
              type="button"
              className="nodrag mx-4 mt-1 self-start text-caption text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
              aria-expanded={more}
              onClick={() => setMore(now => !now)}
            >
              {more ? 'Fewer settings' : `More settings (${hidden})`}
            </button>
          )}
        </div>
      )}
      {problems.length > 0 && (
        <ul role="alert" className="flex flex-col gap-1 border-t px-4 py-3">
          {problems.map(problem => (
            <li
              key={`${problem.input}.${problem.code}`}
              className="text-caption text-destructive"
            >
              {problem.detail}
            </li>
          ))}
        </ul>
      )}
      <Made node={id} type={type} data={data} run={run} />
    </div>
  );
}
