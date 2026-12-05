import type {
  ApprovalRequired,
  Delta,
  Done,
  Error as Failure,
  Reasoning,
  Titled,
  ToolCall,
  ToolResult,
} from './api';

/** The schema's events, whose `type` the server always sends. */
type Sent<T extends {type?: string}> = T & {type: NonNullable<T['type']>};

/** What the reply stream sends, as `send_message` documents it. */
export type StreamEvent =
  | Sent<Reasoning>
  | Sent<Delta>
  | Sent<ToolCall>
  | Sent<ApprovalRequired>
  | Sent<ToolResult>
  | Sent<Done>
  | Sent<Titled>
  | Sent<Failure>;

/** Reads the server-sent events of a response, as their JSON data. */
export async function* readEvents(
  response: Response,
): AsyncGenerator<StreamEvent> {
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
      if (data) yield JSON.parse(data) as StreamEvent;
    }
  }
}
