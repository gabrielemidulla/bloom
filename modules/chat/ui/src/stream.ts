import type {Entry} from './api';

/** An event of a conversation's log, as `stream_events` sends it. */
export type ThreadEvent = Entry['event'];

/**
 * Reads the server-sent events of a conversation's stream, as entries.
 * Ends when the stream does; the caller resumes after its last saved one.
 */
export async function* readEntries(response: Response): AsyncGenerator<Entry> {
  const reader = response
    .body!.pipeThrough(new TextDecoderStream())
    .getReader();
  let buffer = '';
  for (;;) {
    const {value, done} = await reader.read();
    if (done) return;
    buffer += value;
    let end;
    while ((end = buffer.indexOf('\n\n')) >= 0) {
      const data = buffer
        .slice(0, end)
        .split('\n')
        .filter(line => line.startsWith('data:'))
        .map(line => line.slice(5).trimStart())
        .join('\n');
      buffer = buffer.slice(end + 2);
      if (data) yield JSON.parse(data) as Entry;
    }
  }
}
