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
    'Try again when other models are idle, or ask an admin to choose a smaller one.',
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
    'Add a picture to start from, then try again.',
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
};

/** Problems the Models page can fix. */
export const MODEL_PROBLEMS = new Set([
  'model_not_downloaded',
  'role_not_bound',
  'variant_not_in_catalog',
  'insufficient_memory',
  'engine_failed',
]);

/** A problem document, or what a failed request threw. */
export interface Problem {
  code?: string;
  detail?: unknown;
}

/**
 * Says what went wrong, as a title and a hint. An unknown problem's detail
 * is written for whoever reads the logs: Advanced shows it on its own.
 */
export function explain(problem: Problem | null | undefined): [string, string] {
  const known = problem?.code ? PROBLEMS[problem.code] : undefined;
  return known ?? ['Something went wrong.', 'Try again in a moment.'];
}
