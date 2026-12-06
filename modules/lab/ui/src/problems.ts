/**
 * What a failed request says to people. The Lab's problem documents are
 * written for them, so their `detail` is shown as it is; anything else
 * (Bloom unreachable, a bug) gets the caller's sentence.
 */
export function say(error: unknown, otherwise: string): string {
  const detail = (error as {detail?: unknown} | undefined)?.detail;
  return typeof detail === 'string' && detail ? detail : otherwise;
}
