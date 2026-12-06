import type {ToolCallView} from '@bloom/ui/chat';

import type {Entry} from './api';
import type {Problem} from './problems';
import type {ThreadEvent} from './stream';

/** Where a conversation's run is, and since when. */
export type RunState = Extract<ThreadEvent, {type: 'state'}> & {
  since: string;
};

export interface UserTurn {
  kind: 'user';
  /** The message's id. */
  key: string;
  text: string;
  seq: number;
}

/** What the assistant thought, wrote and did between two messages. */
export interface AssistantTurn {
  kind: 'assistant';
  key: string;
  /** Its first event. */
  seq: number;
  content: string;
  reasoning: string;
  thinkingSince: string | null;
  thoughtSeconds: number | null;
  tools: ToolCallView[];
  done: boolean;
  error: Problem | null;
  /** The model could not use tools, so it only chatted. */
  noTools: boolean;
  /** While its model loads before the first word: what to say of it. */
  loading: string | null;
  /** How the run ended after it, when it stopped or failed. */
  ended: RunState | null;
}

export type Turn = UserTurn | AssistantTurn;

/** A message sent while the assistant worked, which it has not read. */
export interface Queued {
  id: string;
  text: string;
}

export interface Folded {
  turns: Turn[];
  queued: Queued[];
  run: RunState | null;
  title: string | null;
}

/** Runs in these states go on by themselves. */
export const ACTIVE = new Set(['queued', 'working', 'waiting']);

/** What the assistant said or did: what makes a chat unread. */
const NEWS = new Set(['delta', 'done', 'error', 'tool_call', 'tool_result']);

/** The events not taken back by a `rewind`. */
function visible(entries: Entry[]): Entry[] {
  let kept: Entry[] = [];
  for (const entry of entries) {
    if (entry.event.type === 'rewind') {
      const to = entry.event.to;
      kept = kept.filter(other => other.seq < to);
    } else {
      kept.push(entry);
    }
  }
  return kept;
}

const seconds = (from: string, to: string) =>
  Math.max(1, Math.round((Date.parse(to) - Date.parse(from)) / 1000));

/**
 * The thread as it reads: the saved events, then the pieces of text being
 * written after them.
 */
export function fold(saved: Entry[], pieces: Entry[]): Folded {
  const turns: Turn[] = [];
  const queued = new Map<string, string>();
  let run: RunState | null = null;
  let title: string | null = null;

  const answering = (entry: Entry): AssistantTurn => {
    const last = turns.at(-1);
    if (last?.kind === 'assistant' && !last.ended) return last;
    const turn: AssistantTurn = {
      kind: 'assistant',
      key: `a${entry.seq}`,
      seq: entry.seq,
      content: '',
      reasoning: '',
      thinkingSince: null,
      thoughtSeconds: null,
      tools: [],
      done: false,
      error: null,
      noTools: false,
      loading: null,
      ended: null,
    };
    turns.push(turn);
    return turn;
  };
  const update = (entry: Entry, id: string, change: Partial<ToolCallView>) => {
    const turn = answering(entry);
    turn.tools = turn.tools.map(call =>
      call.id === id ? {...call, ...change} : call,
    );
  };

  for (const entry of [...visible(saved), ...pieces]) {
    const event = entry.event;
    switch (event.type) {
      case 'message':
        queued.delete(event.id);
        turns.push({
          kind: 'user',
          key: event.id,
          text: event.text,
          seq: entry.seq,
        });
        break;
      case 'queued':
        queued.set(event.id, event.text);
        break;
      case 'title':
        title = event.title;
        break;
      case 'state': {
        run = {...event, since: entry.at};
        if (event.state === 'stopped' || event.state === 'failed') {
          answering(entry).ended = run;
        }
        break;
      }
      case 'loading': {
        // Why it loads again, if it does; else only that it loads.
        const why = event.notes?.find(note =>
          ['reloaded', 'restarted'].includes(note.code),
        );
        answering(entry).loading = why?.message ?? `Loading ${event.model}`;
        break;
      }
      case 'reasoning': {
        const turn = answering(entry);
        turn.reasoning += event.text;
        turn.thinkingSince ??= entry.at;
        break;
      }
      case 'delta': {
        const turn = answering(entry);
        if (turn.thinkingSince && turn.thoughtSeconds === null) {
          turn.thoughtSeconds = seconds(turn.thinkingSince, entry.at);
        }
        turn.content += event.text;
        break;
      }
      case 'tool_call': {
        const turn = answering(entry);
        turn.tools = [
          ...turn.tools,
          {
            id: event.id,
            name: event.name,
            title: event.title,
            risk: event.risk,
            args: event.args,
            status: 'running',
          },
        ];
        break;
      }
      case 'approval_required':
        update(entry, event.id, {
          status: 'awaiting_approval',
          expiresAt: event.expires_at,
          target: event.target,
        });
        break;
      case 'tool_result':
        update(entry, event.id, {
          status: event.status,
          summary: event.summary,
          preview: event.preview,
        });
        break;
      case 'done':
        answering(entry).done = true;
        break;
      case 'error': {
        const turn = answering(entry);
        if (event.code === 'tools_unavailable') turn.noTools = true;
        else turn.error = event;
        break;
      }
    }
  }
  return {
    turns,
    queued: [...queued].map(([id, text]) => ({id, text})),
    run,
    title,
  };
}

/** The first event the person has not seen that is news to them. */
export function firstNews(saved: Entry[], read: number): number | null {
  const entry = visible(saved).find(
    entry => entry.seq > read && NEWS.has(entry.event.type),
  );
  return entry?.seq ?? null;
}
