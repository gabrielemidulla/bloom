/**
 * A node on the canvas: its sockets, the values set on it, how it is doing
 * in the run, and what it made.
 */

import {
  Button,
  cn,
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
  SelectItem,
  SelectTrigger,
  SelectValue,
  StatusDot,
  Textarea,
} from '@bloom/ui';
import {Handle, type NodeProps, Position} from '@xyflow/react';
import {
  CopyIcon,
  EllipsisIcon,
  PlayIcon,
  PlugIcon,
  Trash2Icon,
  UploadIcon,
  WorkflowIcon,
  XIcon,
} from 'lucide-react';
import {useEffect, useId, useRef, useState} from 'react';

import type {InputSpec, Node, NodeType, Painter} from './api';
import {
  connect,
  folded,
  inputsOf,
  isLink,
  limits,
  refusal,
  setInput,
  type Socket,
  supported,
  toClassic,
  unconvertible,
  type Value,
} from './graph';
import {useLab} from './lab';
import {Picture} from './picture';
import type {NodeRun} from './run';

/** Whether a value is set: neither null nor left out. */
function given<T>(value: T | null | undefined): value is T {
  return value !== null && value !== undefined;
}

/** Optional settings past this many fold under "More settings". */
const FOLD = 3;

// Monochrome, so a socket's shape says what it carries. Handles, which
// never leave one model call, are capsules; their labels tell them apart.
const HANDLE = 'w-4! rounded-full';
const SHAPE: Record<Socket, string> = {
  text: 'rounded-full',
  number: 'rotate-45 rounded-xs',
  image: 'rounded-xs',
  model: HANDLE,
  clip: HANDLE,
  vae: HANDLE,
  conditioning: HANDLE,
  latent: HANDLE,
};

function Socket({
  kind,
  name,
  type,
  label,
  connected,
}: {
  kind: 'target' | 'source';
  name: string;
  type: Socket;
  label: string;
  connected: boolean;
}) {
  return (
    <Handle
      type={kind}
      id={name}
      position={kind === 'target' ? Position.Left : Position.Right}
      aria-label={label}
      className={cn(
        'size-3! border-2! border-muted-foreground! transition-colors duration-(--duration-fast)',
        connected ? 'bg-foreground! border-foreground!' : 'bg-background!',
        SHAPE[type],
      )}
    />
  );
}

/**
 * The keyboard's and the finger's way to connect an input: the outputs
 * that may feed it, by node.
 */
function ConnectMenu({
  node,
  input,
  compact,
}: {
  node: string;
  input: InputSpec;
  compact: boolean;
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
          size={compact ? 'icon-sm' : 'sm'}
          aria-label={`Connect ${input.label}`}
          className="nodrag -my-1"
        >
          <PlugIcon />
          {!compact && 'Connect'}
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
              <span className="truncate">
                {output.label} of “{id}”
              </span>
              <span className="ml-auto pl-4 text-caption text-muted-foreground">
                {title}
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
        <SelectTrigger id={id} className="nodrag h-9" aria-invalid={invalid}>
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
  if (field.kind === 'picture') {
    return (
      <div className="flex flex-col gap-2">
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
        input={input}
        painter={painter}
        value={typeof value === 'number' ? value : undefined}
        invalid={invalid}
        onChange={set}
      />
    );
  }
  const text = typeof value === 'string' ? value : '';
  const Control = field.kind === 'long_text' ? Textarea : Input;
  return (
    <Control
      id={id}
      value={text}
      placeholder={field.placeholder ?? undefined}
      maxLength={20_000}
      aria-invalid={invalid}
      className={cn(
        'nodrag nowheel',
        field.kind === 'long_text' && 'min-h-16 resize-y py-2',
      )}
      onChange={event => set(event.target.value)}
    />
  );
}

/**
 * A number, kept as typed while it is not one yet (`-`, `1.`, out of
 * range): only a number in range is saved. A model's setting takes the
 * range its model declares.
 */
function NumberField({
  id,
  input,
  painter,
  value,
  invalid,
  onChange,
}: {
  id: string;
  input: InputSpec;
  painter: Painter | null;
  value: number | undefined;
  invalid: boolean;
  onChange: (value: number | undefined) => void;
}) {
  const field = input.field!;
  const {minimum, maximum} = limits(input, painter);
  const [text, setText] = useState(value === undefined ? '' : String(value));
  useEffect(() => {
    setText(now =>
      Number(now) === value && now !== '' ? now : (value?.toString() ?? ''),
    );
  }, [value]);
  const fits = (number: number) =>
    Number.isFinite(number) &&
    (!field.integer || Number.isInteger(number)) &&
    !(given(minimum) && number < minimum) &&
    !(given(maximum) && number > maximum);
  const wrong = text !== '' && !fits(Number(text));
  const whole = field.integer ? ', whole' : '';
  const range =
    given(minimum) && given(maximum)
      ? `From ${minimum} to ${maximum}${whole}.`
      : given(minimum)
        ? `At least ${minimum}${whole}.`
        : field.integer
          ? 'A whole number.'
          : 'A number.';
  return (
    <>
      <Input
        id={id}
        inputMode={field.integer ? 'numeric' : 'decimal'}
        value={text}
        placeholder={
          field.placeholder ??
          (given(field.default) ? String(field.default) : undefined)
        }
        aria-invalid={invalid || wrong}
        aria-describedby={wrong ? `${id}-range` : undefined}
        className="nodrag h-9"
        onChange={event => {
          const next = event.target.value.trim();
          setText(next);
          if (next === '') onChange(undefined);
          else if (fits(Number(next))) onChange(Number(next));
        }}
      />
      {wrong && (
        <p id={`${id}-range`} className="text-caption text-destructive">
          {range}
        </p>
      )}
    </>
  );
}

function InputRow({
  node,
  data,
  input,
  invalid,
  sockets,
}: {
  node: string;
  data: Node;
  input: InputSpec;
  invalid: boolean;
  sockets: boolean;
}) {
  const {painter, change} = useLab();
  const id = useId();
  const value = data.inputs?.[input.name];
  const link = isLink(value) ? value : null;
  return (
    <div className="relative px-4 py-1.5">
      {sockets && input.type && (
        <Socket
          kind="target"
          name={input.name}
          type={input.type}
          label={`${input.label} in`}
          connected={link !== null}
        />
      )}
      <div className="flex min-h-7 items-center justify-between gap-2">
        <label
          htmlFor={input.field && !link ? id : undefined}
          className={cn(
            'text-caption text-muted-foreground',
            invalid && 'text-destructive',
          )}
        >
          {input.label}
          {input.required && <span className="sr-only"> (needed)</span>}
        </label>
        {input.type && !link && (
          <ConnectMenu node={node} input={input} compact={!!input.field} />
        )}
      </div>
      {link ? (
        <div className="flex items-center gap-1 rounded-(--radius-chip) bg-muted py-1 pr-1 pl-2.5 text-caption">
          <span className="min-w-0 flex-1 truncate">from “{link.from}”</span>
          <Button
            variant="ghost"
            size="icon-sm"
            className="nodrag"
            aria-label={`Disconnect ${input.label}`}
            onClick={() =>
              change(doc => setInput(doc, node, input.name, undefined))
            }
          >
            <XIcon />
          </Button>
        </div>
      ) : (
        input.field && (
          <Field
            node={node}
            input={input}
            value={value}
            invalid={invalid}
            painter={painter}
            id={id}
          />
        )
      )}
    </div>
  );
}

function Status({run}: {run: NodeRun | undefined}) {
  switch (run?.state) {
    case 'running':
      return <StatusDot state="progress" label="Running" />;
    case 'waiting':
      return <StatusDot state="pending" label="Waiting for the model" />;
    case 'cached':
      return <StatusDot state="off" label="Reused" />;
    case 'failed':
      return <StatusDot state="failed" label="Failed" />;
    case 'skipped':
      return <StatusDot state="off" label="Skipped" />;
    case 'cancelled':
      return <StatusDot state="off" label="Stopped" />;
    default:
      return null;
  }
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
  if (!run) return null;
  const outputs = {...run.outputs};
  // A preview shows the picture it is given, as the node that made it has it.
  const shown = data.inputs?.images;
  if (type.type === 'lab.preview_image' && isLink(shown)) {
    const made = lab.run?.nodes[shown.from]?.outputs?.[shown.output];
    if (made) outputs.images = made;
  }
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
  const pictures = Object.values(outputs).flatMap(output =>
    output.type === 'image' ? [output] : [],
  );
  const seed =
    type.type === 'model.generate_image' && outputs.seed?.type === 'number'
      ? outputs.seed.value
      : null;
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
      {pictures.map(picture => (
        <button
          key={picture.id}
          type="button"
          className="nodrag overflow-hidden rounded-(--radius-item) bg-muted"
          aria-label={`Open the picture of “${node}”, ${picture.width} × ${picture.height}`}
          onClick={() => lab.view(picture.id)}
        >
          <Picture id={picture.id} alt="" className="max-h-64 w-full" />
        </button>
      ))}
      {seed !== null && (
        <p className="text-caption text-muted-foreground">
          Seed <span className="font-mono">{seed}</span>
        </p>
      )}
      {run.state === 'failed' && run.error && (
        <p role="alert" className="text-caption text-destructive">
          {run.error.detail}
        </p>
      )}
      {run.state === 'skipped' && (
        <p className="text-caption text-muted-foreground">
          {folded(type)
            ? 'Not run: the picture it is part of was not drawn.'
            : 'Not run: a node it takes from did not finish.'}
        </p>
      )}
    </div>
  );
}

/**
 * A node: on the canvas with its sockets, or as a step of the phone's list
 * without them, where the "from" chips and Connect are its connections.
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
      <header className="flex items-center gap-2 py-2 pr-2 pl-4">
        <div className="min-w-0 flex-1">
          <h3 className="truncate font-medium">{type.title}</h3>
          <p className="truncate font-mono text-caption text-muted-foreground">
            {id}
          </p>
        </div>
        <Status run={run} />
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
            {/* It runs in the call of the VAE Decode it feeds. */}
            {!folded(type) && (
              <DropdownMenuItem onSelect={() => lab.runTo(id)}>
                <PlayIcon />
                Run to here
              </DropdownMenuItem>
            )}
            {convertible && (
              <DropdownMenuItem
                disabled={why !== null}
                onSelect={() =>
                  lab.change(doc => toClassic(doc, id, lab.types))
                }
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
        <p className="border-t px-4 py-3 text-caption text-muted-foreground">
          {lab.painter
            ? (lab.painter.model_name ?? lab.painter.model)
            : 'No image model serves the Lab yet.'}
        </p>
      )}
      {shown.length > 0 && (
        <div className="flex flex-col border-t py-1.5">
          {shown.map(input => (
            <InputRow
              key={input.name}
              node={id}
              data={data}
              input={input}
              invalid={problems.some(problem => problem.input === input.name)}
              sockets={sockets}
            />
          ))}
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
      {sockets && (type.outputs ?? []).length > 0 && (
        <div className="flex flex-col border-t py-1.5">
          {type.outputs!.map(output => (
            <div
              key={output.name}
              className="relative flex min-h-7 items-center justify-end px-4 text-caption text-muted-foreground"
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
