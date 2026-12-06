import assert from 'node:assert/strict';
import {test} from 'node:test';

import type {Painter, Recipe} from './api/index.ts';
import {
  type Draft,
  draftOf,
  EMPTY,
  fitNote,
  fitTo,
  requestOf,
  tuned,
} from './draft.ts';

const KLEIN: Painter = {
  model: 'flux.2-klein-4b',
  model_name: 'FLUX.2 klein 4B',
  variant: 'flux.2-klein-4b-q4_0',
  size: 1024,
  steps: 4,
  max_steps: 12,
  cfg_scale: 1,
  max_cfg_scale: 4,
  negative_prompt: true,
  samplers: ['euler', 'heun'],
  sampler: 'euler',
  init_image: true,
  strength: 0.75,
  ref_images: 4,
};

const SD35: Painter = {
  model: 'sd3.5-medium',
  model_name: 'SD3.5 Medium',
  variant: 'sd3.5-medium-q4_0',
  size: 1024,
  steps: 28,
  max_steps: 50,
  cfg_scale: 4.5,
  max_cfg_scale: 10,
  negative_prompt: true,
  samplers: ['euler', 'dpm++2m'],
  init_image: true,
  strength: 0.75,
  ref_images: 0,
};

const SDXS: Painter = {
  model: 'sdxs-512',
  model_name: 'SDXS 512',
  variant: 'sdxs-512',
  size: 512,
  steps: 1,
};

const ID = 'a'.repeat(64);

function draft(change: Partial<Draft>): Draft {
  return {...EMPTY, prompt: 'A fox', ...change};
}

void test('Simple sends the prompt and shape, and nothing else', () => {
  const tunedDraft = draft({aspect: 'wide', seed: 7, steps: 8});

  assert.deepEqual(requestOf(tunedDraft, false, 0), {
    prompt: 'A fox',
    aspect: 'wide',
  });
});

void test('Advanced sends each setting; picture i takes seed + i', () => {
  const sent = requestOf(
    draft({seed: 2 ** 31 - 1, steps: 8, negative_prompt: ' blur '}),
    true,
    1,
  );

  assert.equal(sent.seed, 0);
  assert.equal(sent.steps, 8);
  assert.equal(sent.negative_prompt, 'blur');
  assert.equal(requestOf(draft({}), true, 3).seed, null);
});

void test('a strength goes only with a starting picture', () => {
  assert.equal(requestOf(draft({strength: 0.4}), true, 0).strength, null);
  assert.equal(
    requestOf(draft({strength: 0.4, init_image: ID}), true, 0).strength,
    0.4,
  );
});

void test('a recipe comes back as it was chosen, for one picture', () => {
  const recipe: Recipe = {
    version: 1,
    model: 'flux.2-klein-4b',
    variant: 'flux.2-klein-4b-q4_0',
    prompt: 'A fox',
    aspect: 'tall',
    seed: 9,
    steps: null,
    ref_images: [ID],
  };

  assert.deepEqual(
    draftOf(recipe),
    draft({aspect: 'tall', seed: 9, ref_images: [ID]}),
  );
  assert.equal(tuned(draftOf(recipe)), true);
  assert.equal(tuned(draft({})), false);
});

void test('a draft a model takes as it is stays as it is', () => {
  const asked = draft({steps: 8, cfg_scale: 2, sampler: 'heun', seed: 1});

  assert.deepEqual(fitTo(asked, KLEIN), {
    draft: asked,
    dropped: [],
    lowered: [],
  });
  assert.equal(fitNote(fitTo(asked, KLEIN), KLEIN), '');
});

void test('what a model does not take is left out, and said', () => {
  const asked = draft({
    steps: 8,
    cfg_scale: 2,
    negative_prompt: 'blur',
    sampler: 'heun',
    init_image: ID,
    strength: 0.5,
    ref_images: [ID],
    seed: 3,
  });

  const fitted = fitTo(asked, SDXS);

  assert.deepEqual(fitted.draft, draft({seed: 3}));
  assert.deepEqual(fitted.dropped, [
    'steps',
    'CFG scale',
    'what to avoid',
    'the sampler heun',
    'a starting picture',
    'reference pictures',
  ]);
  assert.match(fitNote(fitted, SDXS), /^SDXS 512 does not use steps, /);
  assert.equal(
    fitNote(fitTo(draft({ref_images: [ID]}), SDXS), SDXS),
    'SDXS 512 does not use reference pictures, so those were left out.',
  );
});

void test('a setting beyond a range is lowered to the most it takes', () => {
  const fitted = fitTo(draft({steps: 40, cfg_scale: 7}), KLEIN);

  assert.equal(fitted.draft.steps, 12);
  assert.equal(fitted.draft.cfg_scale, 4);
  assert.deepEqual(fitted.lowered, [
    {name: 'Steps', to: 12},
    {name: 'CFG scale', to: 4},
  ]);
  assert.equal(
    fitNote(fitted, KLEIN),
    'Steps lowered to 12 and CFG scale to 4, the most FLUX.2 klein 4B takes.',
  );
});

void test('a recipe of another model keeps its choices, not its defaults', () => {
  // Made on klein with only a seed chosen: SD3.5 draws at its own 28 steps.
  const chosen = draftOf({
    version: 1,
    model: 'flux.2-klein-4b',
    variant: 'flux.2-klein-4b-q4_0',
    prompt: 'A fox',
    seed: 5,
    ref_images: [ID],
  });

  const fitted = fitTo(chosen, SD35);

  assert.equal(fitted.draft.steps, null);
  assert.equal(fitted.draft.seed, 5);
  assert.equal(
    fitNote(fitted, SD35, 'FLUX.2 klein 4B'),
    'Made with FLUX.2 klein 4B. SD3.5 Medium does not use reference ' +
      'pictures, so those were left out.',
  );
});

void test('a model always takes its own default sampler', () => {
  const fixed: Painter = {...SDXS, sampler: 'euler'};

  assert.deepEqual(fitTo(draft({sampler: 'euler'}), fixed).dropped, []);
});
