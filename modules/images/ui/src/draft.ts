/**
 * What the composer holds, and the requests it makes. In Simple only the
 * prompt and shape are sent: everything else is the model's default and a
 * fresh seed. In Advanced the settings the painter's model declares are
 * sent too, and a recipe can be loaded back.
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
  cfg_scale: number | null;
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

/** The settings a person can tune, by what they are called. */
export const TUNED: Record<string, (draft: Draft) => boolean> = {
  steps: draft => draft.steps !== null,
  guidance: draft => draft.cfg_scale !== null || draft.guidance !== null,
  'negative prompt': draft => draft.negative_prompt.trim() !== '',
  sampler: draft => draft.sampler !== null || draft.scheduler !== null,
  seed: draft => draft.seed !== null,
};

/** Whether any setting of the Parameters popover is not its default. */
export function tuned(draft: Draft): boolean {
  return Object.values(TUNED).some(changed => changed(draft));
}

/** The guidance a picture is drawn at, set or the model's own. */
export function guidanceOf(draft: Draft, painter: Painter): number {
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

/**
 * A draft cut to what a model takes, and the names of what was cut: a
 * setting another model declared, which this one would refuse.
 */
export function fitTo(draft: Draft, painter: Painter): [Draft, string[]] {
  const cut: string[] = [];
  const fitted = {...draft};
  const drop = <K extends keyof Draft>(
    name: string,
    key: K,
    value: Draft[K],
  ) => {
    if (JSON.stringify(fitted[key]) === JSON.stringify(value)) return;
    fitted[key] = value;
    if (!cut.includes(name)) cut.push(name);
  };
  const steps = draft.steps;
  if (steps !== null && steps !== painter.steps) {
    if (!painter.max_steps || steps > painter.max_steps) {
      drop('steps', 'steps', null);
    }
  }
  const cfg = draft.cfg_scale;
  if (cfg !== null && cfg !== painter.cfg_scale) {
    if (!painter.max_cfg_scale || cfg > painter.max_cfg_scale) {
      drop('guidance', 'cfg_scale', null);
    }
  }
  const guidance = draft.guidance;
  if (guidance !== null && guidance !== painter.distilled_guidance) {
    const most = painter.max_distilled_guidance;
    if (!most || guidance > most) drop('guidance', 'guidance', null);
  }
  if (!painter.negative_prompt) drop('negative prompt', 'negative_prompt', '');
  // A model always takes its own default, as its recipes repeat it.
  const sampler = draft.sampler;
  if (sampler && sampler !== painter.sampler) {
    if (!painter.samplers?.includes(sampler)) drop('sampler', 'sampler', null);
  }
  const scheduler = draft.scheduler;
  if (scheduler && scheduler !== painter.scheduler) {
    if (!painter.schedulers?.includes(scheduler)) {
      drop('sampler', 'scheduler', null);
    }
  }
  if (!painter.init_image) {
    drop('starting picture', 'init_image', null);
    drop('starting picture', 'strength', null);
  }
  drop(
    'reference pictures',
    'ref_images',
    draft.ref_images.slice(0, painter.ref_images ?? 0),
  );
  drop('count', 'count', Math.min(draft.count, painter.max_count ?? 4));
  return [fitted, cut];
}

/** A recipe as people copy it: what made the picture, as JSON. */
export function recipeText(recipe: Recipe): string {
  return JSON.stringify(recipe, null, 2);
}
