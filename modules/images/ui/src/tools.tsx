/**
 * The composer's toolbar: the shape for everyone; in Advanced, starting and
 * reference pictures, the count and the Parameters popover, each
 * only where the painter's model takes it. The popover opens over the
 * whole composer, which `App` makes its anchor.
 */

import {
  cn,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
  Input,
  Label,
  PopoverContent,
  PopoverTrigger,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Textarea,
  Tooltip,
} from '@bloom/ui';
import {ComposerControl} from '@bloom/ui/chat';
import {
  DicesIcon,
  LayersIcon,
  PlusIcon,
  RotateCcwIcon,
  SlidersHorizontalIcon,
  XIcon,
} from 'lucide-react';
import {useId, useRef} from 'react';

import type {Painter} from './api';
import {
  type Aspect,
  cfgScaleOf,
  type Draft,
  MOST,
  tuned,
  UNTUNED,
} from './draft';
import {ASPECTS, useFile} from './picture';

const SHAPES = Object.keys(ASPECTS) as Aspect[];

/** A small outline of a shape. */
export function ShapeMark({aspect}: {aspect: Aspect}) {
  const {ratio} = ASPECTS[aspect];
  const [width, height] = ratio >= 1 ? [14, 14 / ratio] : [14 * ratio, 14];
  return (
    <span className="flex size-4 items-center justify-center" aria-hidden>
      <span
        className="rounded-[2px] border-[1.5px] border-current"
        style={{width, height}}
      />
    </span>
  );
}

/** The shape chip: "3:4", with the five shapes in its menu. */
export function ShapeChip({
  aspect,
  onChange,
}: {
  aspect: Aspect;
  onChange: (aspect: Aspect) => void;
}) {
  return (
    <DropdownMenu>
      <Tooltip label="Shape">
        <DropdownMenuTrigger asChild>
          <ComposerControl aria-label={`Shape: ${ASPECTS[aspect].label}`}>
            <ShapeMark aspect={aspect} />
            {ASPECTS[aspect].label}
          </ComposerControl>
        </DropdownMenuTrigger>
      </Tooltip>
      <DropdownMenuContent side="top" align="start" className="min-w-40">
        <DropdownMenuLabel>Shape</DropdownMenuLabel>
        <DropdownMenuRadioGroup
          value={aspect}
          onValueChange={value => onChange(value as Aspect)}
        >
          {SHAPES.map(shape => (
            <DropdownMenuRadioItem key={shape} value={shape}>
              <ShapeMark aspect={shape} />
              {ASPECTS[shape].label}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** How many pictures one prompt makes: "×2". */
export function CountChip({
  count,
  onChange,
}: {
  count: number;
  onChange: (count: number) => void;
}) {
  return (
    <DropdownMenu>
      <Tooltip label="How many">
        <DropdownMenuTrigger asChild>
          <ComposerControl aria-label={`Pictures: ${count}`}>
            <LayersIcon />×{count}
          </ComposerControl>
        </DropdownMenuTrigger>
      </Tooltip>
      <DropdownMenuContent side="top" align="start" className="min-w-36">
        <DropdownMenuLabel>Pictures at once</DropdownMenuLabel>
        <DropdownMenuRadioGroup
          value={String(count)}
          onValueChange={value => onChange(Number(value))}
        >
          {Array.from({length: MOST}, (_, index) => index + 1).map(value => (
            <DropdownMenuRadioItem key={value} value={String(value)}>
              ×{value}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** What a picture given to the composer is for. */
export type Use = 'start' | 'reference';

/**
 * `Plus`: a starting or reference picture, as the model takes them.
 * Absent when it takes neither.
 */
export function AddPicture({
  painter,
  draft,
  onPick,
}: {
  painter: Painter;
  draft: Draft;
  onPick: (file: File, use: Use) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const use = useRef<Use>('reference');
  const canStart = Boolean(painter.init_image) && !draft.init_image;
  const canRefer = draft.ref_images.length < (painter.ref_images ?? 0);
  if (!painter.init_image && !painter.ref_images) return null;

  function choose(chosen: Use) {
    use.current = chosen;
    input.current?.click();
  }

  return (
    <>
      <input
        ref={input}
        type="file"
        accept="image/png,image/jpeg,image/webp"
        className="hidden"
        aria-hidden
        tabIndex={-1}
        onChange={event => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (file) onPick(file, use.current);
        }}
      />
      <DropdownMenu>
        <Tooltip label="Add a picture">
          <DropdownMenuTrigger asChild disabled={!canStart && !canRefer}>
            <ComposerControl aria-label="Add a picture">
              <PlusIcon />
            </ComposerControl>
          </DropdownMenuTrigger>
        </Tooltip>
        <DropdownMenuContent side="top" align="start" className="w-64">
          {painter.init_image && (
            <DropdownMenuItem
              disabled={!canStart}
              onSelect={() => choose('start')}
            >
              <span className="flex flex-col">
                <span>Add a starting picture</span>
                <span className="text-caption text-muted-foreground">
                  Changes it, keeping its layout.
                </span>
              </span>
            </DropdownMenuItem>
          )}
          {Boolean(painter.ref_images) && (
            <DropdownMenuItem
              disabled={!canRefer}
              onSelect={() => choose('reference')}
            >
              <span className="flex flex-col">
                <span>Add a reference picture</span>
                <span className="text-caption text-muted-foreground">
                  A face, an object or a style, up to {painter.ref_images}.
                </span>
              </span>
            </DropdownMenuItem>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
    </>
  );
}

/** A picture given to the composer, above its text, to take back. */
export function GivenPicture({
  id,
  use,
  onRemove,
}: {
  id: string;
  use: Use;
  onRemove: () => void;
}) {
  const url = useFile(`/inputs/${id}`);
  const name = use === 'start' ? 'Starting picture' : 'Reference picture';
  return (
    <span className="group relative size-14 shrink-0 overflow-hidden rounded-(--radius-chip) border bg-muted">
      {url && <img src={url} alt={name} className="size-full object-cover" />}
      {use === 'start' && (
        <span className="absolute inset-x-0 bottom-0 bg-(--overlay) py-0.5 text-center text-tiny font-medium text-(--on-art)">
          Start
        </span>
      )}
      <button
        type="button"
        aria-label={`Remove ${name.toLowerCase()}`}
        title={`Remove ${name.toLowerCase()}`}
        onClick={onRemove}
        className="absolute inset-0 flex items-center justify-center bg-(--overlay) text-(--on-art) opacity-0 transition-opacity duration-(--duration-fast) group-hover:opacity-100 focus-visible:opacity-100 [@media(pointer:coarse)]:opacity-60"
      >
        <XIcon className="size-4" />
      </button>
    </span>
  );
}

/** What a model did to the draft: one quiet line, until dismissed. */
export function FitNotice({
  note,
  onDismiss,
}: {
  note: string;
  onDismiss: () => void;
}) {
  return (
    <p
      role="status"
      className="flex basis-full items-start gap-2 text-sm text-muted-foreground"
    >
      <span className="min-w-0 flex-1 text-pretty">{note}</span>
      <button
        type="button"
        aria-label="Dismiss"
        title="Dismiss"
        onClick={onDismiss}
        className="-m-1 shrink-0 rounded-full p-1 transition-colors duration-(--duration-fast) hover:text-foreground"
      >
        <XIcon className="size-4" />
      </button>
    </p>
  );
}

/** One row of the Parameters popover: a label, a reset, a field, a line. */
function Row({
  label,
  hint,
  onReset,
  children,
}: {
  label: string;
  hint: React.ReactNode;
  onReset?: () => void;
  children: (id: string) => React.ReactNode;
}) {
  const id = useId();
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex h-6 items-center justify-between gap-2">
        <Label htmlFor={id}>{label}</Label>
        {onReset && (
          <button
            type="button"
            onClick={onReset}
            className="text-caption text-muted-foreground transition-colors duration-(--duration-fast) hover:text-foreground"
          >
            Reset
          </button>
        )}
      </div>
      {children(id)}
      <p className="text-caption text-muted-foreground">{hint}</p>
    </div>
  );
}

/** A number, or null for "Default". */
function NumberField({
  id,
  value,
  fallback,
  min,
  max,
  step,
  onChange,
  className,
}: {
  id: string;
  value: number | null;
  fallback: string;
  min: number;
  max: number;
  step: number;
  onChange: (value: number | null) => void;
  className?: string;
}) {
  return (
    <Input
      id={id}
      type="number"
      inputMode="decimal"
      min={min}
      max={max}
      step={step}
      value={value ?? ''}
      placeholder={fallback}
      onChange={event => {
        const text = event.target.value;
        const parsed = Number(text);
        onChange(text === '' || Number.isNaN(parsed) ? null : parsed);
      }}
      onBlur={() => {
        if (value === null) return;
        onChange(Math.min(max, Math.max(min, value)));
      }}
      className={cn('tabular-nums', className)}
    />
  );
}

const DEFAULT = 'default';

/** A choice of the model's, with its default first. */
function ChoiceField({
  id,
  value,
  choices,
  fallback,
  onChange,
}: {
  id: string;
  value: string | null;
  choices: string[];
  fallback: string | null | undefined;
  onChange: (value: string | null) => void;
}) {
  return (
    <Select
      value={value ?? DEFAULT}
      onValueChange={next => onChange(next === DEFAULT ? null : next)}
    >
      <SelectTrigger id={id}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={DEFAULT}>
          {fallback ? `Default (${fallback})` : 'Default'}
        </SelectItem>
        {choices.map(choice => (
          <SelectItem key={choice} value={choice} className="font-mono">
            {choice}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/**
 * `SlidersHorizontal`: opens the Parameters popover. A dot says something
 * is not its default.
 */
export function Parameters({draft}: {draft: Draft}) {
  return (
    <Tooltip label="Parameters">
      <PopoverTrigger asChild>
        <ComposerControl aria-label="Parameters" className="relative">
          <SlidersHorizontalIcon />
          {tuned(draft) && (
            <span
              aria-hidden
              className="absolute top-1.5 right-1.5 size-1.5 rounded-full bg-foreground"
            />
          )}
        </ComposerControl>
      </PopoverTrigger>
    </Tooltip>
  );
}

/** The settings the painter's model declares, over the composer. */
export function ParametersPanel({
  painter,
  draft,
  onChange,
}: {
  painter: Painter;
  draft: Draft;
  onChange: (draft: Draft) => void;
}) {
  const set = (change: Partial<Draft>) => onChange({...draft, ...change});
  const low = cfgScaleOf(draft, painter) <= 1;
  const samplers = painter.samplers ?? [];
  const schedulers = painter.schedulers ?? [];
  return (
    <PopoverContent
      side="top"
      align="start"
      aria-label="Parameters"
      className="flex flex-col overflow-hidden p-0"
    >
      <div className="flex h-12 shrink-0 items-center justify-between gap-2 border-b px-4">
        <h2 className="text-label font-medium">Parameters</h2>
        {tuned(draft) && (
          <button
            type="button"
            onClick={() => set(UNTUNED)}
            className="inline-flex items-center gap-1.5 text-caption text-muted-foreground transition-colors duration-(--duration-fast) hover:text-foreground"
          >
            <RotateCcwIcon className="size-3.5" />
            Reset all
          </button>
        )}
      </div>
      <div className="flex min-h-0 flex-col gap-5 overflow-y-auto p-4 pb-8 [mask-image:linear-gradient(to_bottom,black_calc(100%-2rem),transparent)]">
        {painter.max_steps && (
          <Row
            label="Steps"
            hint="More steps, more detail, more time."
            onReset={
              draft.steps === null ? undefined : () => set({steps: null})
            }
          >
            {id => (
              <NumberField
                id={id}
                value={draft.steps}
                fallback={`Default (${painter.steps})`}
                min={1}
                max={painter.max_steps ?? painter.steps}
                step={1}
                onChange={steps => set({steps})}
              />
            )}
          </Row>
        )}
        {painter.max_guidance && (
          <Row
            label="Guidance"
            hint="How strictly it follows your words."
            onReset={
              draft.guidance === null ? undefined : () => set({guidance: null})
            }
          >
            {id => (
              <NumberField
                id={id}
                value={draft.guidance}
                fallback={`Default (${painter.guidance})`}
                min={0}
                max={painter.max_guidance ?? 0}
                step={0.5}
                onChange={guidance => set({guidance})}
              />
            )}
          </Row>
        )}
        {painter.max_cfg_scale && (
          <Row
            label="CFG scale"
            hint="How strictly it follows your words, and what to avoid."
            onReset={
              draft.cfg_scale === null
                ? undefined
                : () => set({cfg_scale: null})
            }
          >
            {id => (
              <NumberField
                id={id}
                value={draft.cfg_scale}
                fallback={`Default (${painter.cfg_scale ?? 1})`}
                min={1}
                max={painter.max_cfg_scale ?? 1}
                step={0.5}
                onChange={cfg_scale => set({cfg_scale})}
              />
            )}
          </Row>
        )}
        {samplers.length > 1 && (
          <Row
            label="Sampler"
            hint="The method used to form the picture."
            onReset={
              draft.sampler === null ? undefined : () => set({sampler: null})
            }
          >
            {id => (
              <ChoiceField
                id={id}
                value={draft.sampler}
                choices={samplers}
                fallback={painter.sampler}
                onChange={sampler => set({sampler})}
              />
            )}
          </Row>
        )}
        {schedulers.length > 1 && (
          <Row
            label="Scheduler"
            hint="How the noise is taken away, step by step."
            onReset={
              draft.scheduler === null
                ? undefined
                : () => set({scheduler: null})
            }
          >
            {id => (
              <ChoiceField
                id={id}
                value={draft.scheduler}
                choices={schedulers}
                fallback={painter.scheduler}
                onChange={scheduler => set({scheduler})}
              />
            )}
          </Row>
        )}
        <Row
          label="Seed"
          hint={
            draft.seed !== null && draft.count > 1
              ? `×${draft.count} uses this seed and the next ${draft.count - 1}.`
              : 'Same seed and prompt, same picture.'
          }
          onReset={draft.seed === null ? undefined : () => set({seed: null})}
        >
          {id => (
            <div className="flex gap-2">
              <NumberField
                id={id}
                value={draft.seed}
                fallback="Random"
                min={0}
                max={2 ** 31 - 1}
                step={1}
                onChange={seed => set({seed})}
                className={draft.seed === null ? undefined : 'font-mono'}
              />
              <ComposerControl
                label="A random seed"
                className="size-10 border"
                onClick={() => set({seed: Math.floor(Math.random() * 2 ** 31)})}
              >
                <DicesIcon />
              </ComposerControl>
            </div>
          )}
        </Row>
        {painter.negative_prompt && (
          <Row
            label="Avoid"
            hint={
              low && draft.negative_prompt.trim()
                ? 'Works only with a CFG scale above 1: raise it above.'
                : 'What you don’t want to see.'
            }
            onReset={
              draft.negative_prompt
                ? () => set({negative_prompt: ''})
                : undefined
            }
          >
            {id => (
              <Textarea
                id={id}
                rows={2}
                maxLength={2000}
                value={draft.negative_prompt}
                placeholder="Blur, text, extra fingers"
                aria-invalid={low && Boolean(draft.negative_prompt.trim())}
                onChange={event => set({negative_prompt: event.target.value})}
                className="min-h-16"
              />
            )}
          </Row>
        )}
        {painter.init_image && draft.init_image && (
          <Row
            label="Change"
            hint="How far to move from the starting picture."
            onReset={
              draft.strength === null ? undefined : () => set({strength: null})
            }
          >
            {id => (
              <NumberField
                id={id}
                value={draft.strength}
                fallback={`Default (${painter.strength ?? 0.75})`}
                min={0.05}
                max={1}
                step={0.05}
                onChange={strength => set({strength})}
              />
            )}
          </Row>
        )}
      </div>
    </PopoverContent>
  );
}
