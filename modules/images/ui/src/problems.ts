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
  generation_failed: [
    'The picture could not be made.',
    'Try another prompt or shape.',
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

/** Says what went wrong, as a title and a hint. */
export function explain(problem: Problem | null | undefined): [string, string] {
  const known = problem?.code ? PROBLEMS[problem.code] : undefined;
  if (known) return known;
  const detail = typeof problem?.detail === 'string' ? problem.detail : '';
  return ['Something went wrong.', detail || 'Try again in a moment.'];
}
