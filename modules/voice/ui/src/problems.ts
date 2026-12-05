/** What people read when a model cannot help, by problem code. */
const PROBLEMS: Record<string, [string, string]> = {
  model_not_downloaded: [
    'A model Voice needs is still downloading.',
    'Try again once it is ready. An admin can follow the download on the Models page.',
  ],
  role_not_bound: [
    'A model Voice needs is not set up.',
    'An admin can choose one on the Models page.',
  ],
  insufficient_memory: [
    'There is not enough memory to run the model right now.',
    'Try again when the machine is less busy.',
  ],
  queue_full: ['The models are busy.', 'Try again in a moment.'],
  engine_failed: [
    'A model could not start.',
    'Try again. If it keeps failing, an admin can look at the Models page.',
  ],
  engine_error: [
    'A model stopped while working.',
    'Try again. If it keeps failing, an admin can look at the Models page.',
  ],
  no_speech: [
    'No speech was heard in this recording.',
    'Check the microphone, then record again.',
  ],
  not_audio: [
    'That file is not a recording.',
    'Choose an audio file, such as .mp3, .m4a, .wav, .ogg or .webm.',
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
  'engine_failed',
  'engine_error',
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

/** Reads the problem document of a failed response. */
export async function problemOf(response: Response): Promise<Problem> {
  try {
    return (await response.json()) as Problem;
  } catch {
    return {code: 'offline'};
  }
}
