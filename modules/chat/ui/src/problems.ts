/** What people read when the model cannot answer, by problem code. */
const PROBLEMS: Record<string, [string, string]> = {
  model_not_downloaded: [
    'The chat model is still downloading.',
    'The Assistant answers as soon as it is ready. You can follow the download on the Models page.',
  ],
  role_not_bound: [
    'No chat model is set up yet.',
    'An admin can choose one on the Models page.',
  ],
  variant_not_in_catalog: [
    'The chat model was removed.',
    'An admin can choose another one on the Models page.',
  ],
  insufficient_memory: [
    'There is not enough memory to run the chat model right now.',
    'Try again when the machine is less busy, or ask an admin for a smaller model.',
  ],
  queue_full: ['The model is busy answering others.', 'Try again in a moment.'],
  engine_failed: [
    'The chat model could not start.',
    'Try again. If it keeps failing, an admin can look at the Models page.',
  ],
  engine_error: [
    'The chat model stopped while answering.',
    'Try again. If it keeps failing, an admin can look at the Models page.',
  ],
  empty_answer: [
    'The model returned an empty answer.',
    'Try again. Your question was not saved.',
  ],
  already_answering: [
    'The Assistant is still answering in this conversation.',
    'Wait for the reply, or stop it.',
  ],
  sandbox_refused: [
    'Bloom’s sandbox stopped the Assistant from doing something.',
    'Its logs say what. An admin can find them on its page under Modules.',
  ],
  offline: [
    'Bloom cannot be reached.',
    'Check your connection, then try again.',
  ],
};

/** Problems the Models page can explain or fix. */
export const MODEL_PROBLEMS = new Set([
  'model_not_downloaded',
  'role_not_bound',
  'variant_not_in_catalog',
  'engine_failed',
  'engine_error',
]);

/** A problem document, or an `error` event of the reply stream. */
export interface Problem {
  code?: string;
  detail?: unknown;
}

/** Says why the model could not answer, as a title and a hint. */
export function explain(problem: Problem): [string, string] {
  const known = problem.code ? PROBLEMS[problem.code] : undefined;
  if (known) return known;
  const detail = typeof problem.detail === 'string' ? problem.detail : '';
  return [
    'The Assistant could not answer.',
    detail || 'Try again in a moment.',
  ];
}
