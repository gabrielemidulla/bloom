/** A problem document, or an `error` event of the reply stream. */
export interface Problem {
  code?: string;
  status?: number;
  detail?: unknown;
}

/** What people read when a turn ends without an answer, and the way on. */
export interface Explained {
  message: string;
  /** Open the Models page, or ask again. */
  action: 'models' | 'retry';
}

// The gateway's and the agent's codes, grouped by what people can do.
const NO_MODEL = new Set([
  'model_unavailable',
  'model_not_downloaded',
  'role_not_bound',
  'variant_not_in_catalog',
  'engine_failed',
]);
const BUSY = new Set(['model_busy', 'queue_full']);
const NO_MEMORY = new Set(['out_of_memory', 'insufficient_memory']);

/** The stream ended, or never started, without a word from the server. */
export const CONNECTION_LOST = 'connection_lost';

/** Says why the model could not answer. */
export function explain(problem: Problem): Explained {
  const code = problem.code ?? '';
  if (NO_MODEL.has(code)) {
    return {message: 'No chat model is ready.', action: 'models'};
  }
  if (BUSY.has(code) || problem.status === 429) {
    return {
      message: 'The GPU is busy. Try again in a moment.',
      action: 'retry',
    };
  }
  if (NO_MEMORY.has(code)) {
    return {message: 'The model ran out of memory.', action: 'retry'};
  }
  if (code === CONNECTION_LOST) {
    return {message: 'Connection lost while answering.', action: 'retry'};
  }
  return {
    message: 'Something went wrong. Nothing was changed.',
    action: 'retry',
  };
}
