/**
 * What the composer holds, and the requests it makes. In Simple only the
 * prompt and shape are sent: everything else is the model's default and a
 * fresh seed. In Advanced the settings the painter's model declares are
 * sent too, and a recipe can be loaded back.
 *
 * `fitTo` mirrors the model manager's checks of what a model declares
 * (`image_inputs`): change them together.
 */

import type {Generation, GenerationIn, Painter, Recipe} from './api';

export type Aspect = Generation['aspect'];

/** The prompt, its shape and, in Advanced, how to draw it. */
export interface Draft {
  prompt: string;
  aspect: Aspect;
  /** How many pictures to make at once. */
  count: number;
  /** null: the model's default, or a fresh seed. */
  seed: number | null;
  steps: number | null;
  /** Classifier-free guidance, the CFG scale. */
  cfg_scale: number | null;
  /** The guidance a distilled model takes. */
  guidance: number | null;
  negative_prompt: string;
  sampler: string | null;
  scheduler: string | null;
  /** Input ids. */
  init_image: string | null;
  strength: number | null;
  ref_images: string[];
}

export const EMPTY: Draft = {
  prompt: '',
  aspect: 'square',
  count: 1,
  seed: null,
  steps: null,
  cfg_scale: null,
  guidance: null,
  negative_prompt: '',
  sampler: null,
  scheduler: null,
  init_image: null,
  strength: null,
  ref_images: [],
};

/** The most pictures one prompt makes at once. */
export const MOST = 4;

/** The settings of the Parameters popover, back to the model's defaults. */
export const UNTUNED = {
  seed: null,
  steps: null,
  cfg_scale: null,
  guidance: null,
  negative_prompt: '',
  sampler: null,
  scheduler: null,
  strength: null,
} satisfies Partial<Draft>;

/** Whether any setting of the Parameters popover is not its default. */
export function tuned(draft: Draft): boolean {
  return Object.entries(UNTUNED).some(
    ([key, none]) => draft[key as keyof typeof UNTUNED] !== none,
  );
}

/** The CFG scale a picture is drawn at, set or the model's own. */
export function cfgScaleOf(draft: Draft, painter: Painter): number {
  return draft.cfg_scale ?? painter.cfg_scale ?? 1;
}

/**
 * The request for picture `index` of a draft. A fixed seed makes picture
 * i with seed + i, so a count is a set of different pictures that can be
 * made again.
 */
export function requestOf(
  draft: Draft,
  advanced: boolean,
  index: number,
): GenerationIn {
  const prompt = draft.prompt.trim();
  if (!advanced) return {prompt, aspect: draft.aspect};
  return {
    prompt,
    aspect: draft.aspect,
    seed: draft.seed === null ? null : (draft.seed + index) % 2 ** 31,
    steps: draft.steps,
    cfg_scale: draft.cfg_scale,
    guidance: draft.guidance,
    negative_prompt: draft.negative_prompt.trim() || null,
    sampler: draft.sampler,
    scheduler: draft.scheduler,
    init_image: draft.init_image,
    strength: draft.init_image ? draft.strength : null,
    ref_images: draft.ref_images,
  };
}

/** "Use these settings": a recipe back in the composer, for one picture. */
export function draftOf(recipe: Recipe): Draft {
  return {
    prompt: recipe.prompt,
    aspect: recipe.aspect ?? 'square',
    count: 1,
    seed: recipe.seed ?? null,
    steps: recipe.steps ?? null,
    cfg_scale: recipe.cfg_scale ?? null,
    guidance: recipe.guidance ?? null,
    negative_prompt: recipe.negative_prompt ?? '',
    sampler: recipe.sampler ?? null,
    scheduler: recipe.scheduler ?? null,
    init_image: recipe.init_image ?? null,
    strength: recipe.strength ?? null,
    ref_images: recipe.ref_images ?? [],
  };
}

/** A draft as a model takes it: what was left out, and what lowered. */
export interface Fitted {
  draft: Draft;
  dropped: string[];
  lowered: string[];
}

/**
 * A draft cut to what a model takes. A setting it does not declare is
 * dropped, back to its default; one above its range is lowered to the
 * most it takes. A model always takes its own default.
 */
export function fitTo(draft: Draft, painter: Painter): Fitted {
  const fitted = {...draft};
  const dropped: string[] = [];
  const lowered: string[] = [];
  const note = (list: string[], name: string) => {
    if (!list.includes(name)) list.push(name);
  };

  const ranges = [
    ['steps', 'steps', painter.steps, painter.max_steps],
    ['CFG scale', 'cfg_scale', painter.cfg_scale ?? 1, painter.max_cfg_scale],
    ['guidance', 'guidance', painter.guidance, painter.max_guidance],
  ] as const;
  for (const [name, key, fallback, most] of ranges) {
    const value = fitted[key];
    if (value === null || value === fallback) continue;
    if (!most) {
      fitted[key] = null;
      note(dropped, name);
    } else if (value > most) {
      fitted[key] = most;
      note(lowered, name);
    }
  }
  if (!painter.negative_prompt && fitted.negative_prompt.trim()) {
    fitted.negative_prompt = '';
    note(dropped, 'what to avoid');
  }
  const choices = [
    ['sampler', 'sampler', painter.sampler, painter.samplers],
    ['scheduler', 'scheduler', painter.scheduler, painter.schedulers],
  ] as const;
  for (const [name, key, fallback, offered] of choices) {
    const value = fitted[key];
    if (value && value !== fallback && !offered?.includes(value)) {
      fitted[key] = null;
      note(dropped, name);
    }
  }
  if (!painter.init_image && fitted.init_image) {
    fitted.init_image = null;
    fitted.strength = null;
    note(dropped, 'the picture to start from');
  }
  const most = painter.ref_images ?? 0;
  if (fitted.ref_images.length > most) {
    fitted.ref_images = fitted.ref_images.slice(0, most);
    note(
      dropped,
      most ? 'some pictures to take after' : 'pictures to take after',
    );
  }
  return {draft: fitted, dropped, lowered};
}

function listOf(names: string[]): string {
  return names.length < 2
    ? names.join('')
    : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
}

/** Its first letter in capitals. */
function sentence(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * One line on what a model did to a draft, and on a recipe made with
 * another model; empty when nothing is worth saying.
 */
export function fitNote(
  fitted: Fitted,
  painter: Painter,
  madeWith?: string | null,
): string {
  const name = painter.model_name ?? painter.model;
  const parts: string[] = [];
  if (madeWith && madeWith !== name) {
    parts.push(`Made with ${madeWith}; ${name} draws it differently`);
  }
  if (fitted.dropped.length) {
    parts.push(`${name} cannot take ${listOf(fitted.dropped)}: left out`);
  }
  if (fitted.lowered.length) {
    parts.push(`${listOf(fitted.lowered)} lowered to the most it takes`);
  }
  return parts.length ? `${sentence(parts.join('. '))}.` : '';
}

/** A recipe as people copy it: what was chosen, as JSON. */
export function recipeText(recipe: Recipe): string {
  return JSON.stringify(recipe, null, 2);
}
