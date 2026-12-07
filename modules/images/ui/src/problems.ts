/** What people read when a picture cannot be made, by problem code. */
const PROBLEMS: Record<string, [string, string]> = {
  model_not_downloaded: [
    'The image model is not downloaded yet.',
    'An admin can download it on the Models page. Then try again.',
  ],
  role_not_bound: [
    'No image model is set up.',
    'An admin can choose one on the Models page.',
  ],
  variant_not_in_catalog: [
    'The image model was removed.',
    'An admin can choose another one on the Models page.',
  ],
  insufficient_memory: [
    'The image model does not fit in memory.',
    'Ask an admin to choose a smaller model, or to unload another one.',
  ],
  queue_full: ['The models are busy.', 'Try again in a moment.'],
  engine_failed: [
    'The image model could not start.',
    'Try again. If it keeps failing, an admin can look at the Models page.',
  ],
  engine_error: [
    'The image model stopped while drawing.',
    'Try again. If it keeps failing, an admin can look at the Models page.',
  ],
  model_error: [
    'The image model couldn’t draw this.',
    'Try again. If it keeps failing, an admin can look at the Models page.',
  ],
  generation_failed: [
    'The picture could not be made.',
    'Try another prompt or shape.',
  ],
  feature_unsupported: [
    'The image model cannot take one of these settings.',
    'Reset the parameters, then try again.',
  ],
  parameter_out_of_range: [
    'A setting is more than the image model takes.',
    'Lower it in the parameters, then try again.',
  ],
  negative_prompt_unused: [
    'What to avoid works only with a CFG scale above 1.',
    'Raise the CFG scale in the parameters, or clear what to avoid.',
  ],
  init_image_required: [
    'The starting picture is missing.',
    'Add a starting picture, then try again.',
  ],
  invalid_image: [
    'That picture cannot be read, or is too large.',
    'Use a PNG, JPEG or WebP of at most 40 megapixels.',
  ],
  input_not_found: [
    'A picture this used is no longer kept.',
    'Add it again, then try again.',
  ],
  offline: [
    'Bloom cannot be reached.',
    'Check your connection, then try again.',
  ],
  // Where the model runs on another machine: a cloud provider or a worker.
  provider_unreachable: [
    'The machine that draws these pictures cannot be reached.',
    'Try again in a moment. If it keeps failing, an admin can look at the Models page.',
  ],
  provider_key_rejected: [
    'The machine that draws these pictures refused Bloom.',
    'An admin can enter its key or token again on the Models page.',
  ],
  provider_error: [
    'The machine that draws these pictures answered something unexpected.',
    'Try again. If it keeps failing, an admin can look at the Models page.',
  ],
  worker_model_missing: [
    'The image model is no longer on the machine that draws it.',
    'An admin can download it there again, or choose another one on the Models page.',
  ],
  worker_incompatible: [
    'The machine that draws these pictures runs another Bloom release.',
    'An admin can update it so that both run the same one.',
  ],
};

/** Problems the Models page can fix. */
export const MODEL_PROBLEMS = new Set([
  'model_not_downloaded',
  'role_not_bound',
  'variant_not_in_catalog',
  'insufficient_memory',
  'engine_failed',
  'provider_key_rejected',
  'worker_model_missing',
  'worker_incompatible',
]);

/** A problem document, or what a failed request threw. */
export interface Problem {
  code?: string;
  detail?: unknown;
}

/** How many reference pictures the model manager says would fit. */
const AT_MOST =
  /Send at most (\d+) reference pictures?\b|Send it without reference pictures/;
/** Whether it says that fewer LoRAs would fit, instead or as well. */
const FEWER_LORAS = /draw with fewer LoRAs/i;
/** Whether it says that only fewer of both would fit. */
const BOTH = /Send fewer reference pictures and draw with fewer LoRAs/;
const SMALLER = 'or ask an admin to choose a smaller model.';

/**
 * Says what went wrong, as a title and a hint. An unknown problem's detail
 * is written for whoever reads the logs: Advanced shows it on its own. A
 * picture with more reference pictures or LoRAs than fit is told what
 * does, in both modes: that is what the person can change.
 */
export function explain(problem: Problem | null | undefined): [string, string] {
  const known = problem?.code ? PROBLEMS[problem.code] : undefined;
  if (!known) return ['Something went wrong.', 'Try again in a moment.'];
  const detail =
    problem?.code === 'insufficient_memory' &&
    typeof problem.detail === 'string'
      ? problem.detail
      : '';
  if (BOTH.test(detail)) {
    return [
      'These reference pictures and LoRAs do not fit in memory together.',
      `Use fewer reference pictures and fewer LoRAs, ${SMALLER}`,
    ];
  }
  const most = AT_MOST.exec(detail);
  const loras = FEWER_LORAS.test(detail);
  if (!most) {
    if (!loras) return known;
    return [
      'These LoRAs do not fit in memory now.',
      `Draw with fewer LoRAs, ${SMALLER}`,
    ];
  }
  const orLoras = loras ? ' or fewer LoRAs' : '';
  if (most[1] === undefined) {
    return [
      'Reference pictures do not fit in memory now.',
      `Try without reference pictures${orLoras}, ${SMALLER}`,
    ];
  }
  const count = Number(most[1]);
  const pictures = count === 1 ? 'picture' : 'pictures';
  return [
    'These are more reference pictures than fit in memory.',
    `Use at most ${count} reference ${pictures}${orLoras}, ${SMALLER}`,
  ];
}
