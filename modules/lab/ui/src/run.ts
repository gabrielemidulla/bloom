/**
 * A run as its event log tells it: the run's state and each node's.
 * Saved events come once each, in order; live ones (a picture's progress
 * and preview, a chat's text so far) come between them and are replaced by
 * the next saved event of their node, all but the preview: a sampler keeps
 * showing its last for as long as the page does, as ComfyUI's does.
 */

import type {Entry, Failure, NodeEvent, Preview, Run} from './api';

export type RunState = Run['state'];
export type Outputs = NonNullable<NodeEvent['outputs']>;

export interface NodeRun {
  state: NodeEvent['state'];
  /** The run it is of, to ask for the whole of a text it made. */
  run?: string;
  progress?: number | null;
  text?: string | null;
  preview?: Preview | null;
  outputs?: Outputs | null;
  notes?: string[] | null;
  error?: Failure | null;
}

export interface RunView {
  /** The run's id. */
  id: string;
  state: RunState;
  error?: Failure | null;
  nodes: Record<string, NodeRun>;
  /** The last saved event's seq, to resume after. */
  seq: number;
  /**
   * What each node showed in the runs this page followed before, so a node
   * keeps its place, and its picture dimmed, until it shows anew.
   */
  before: Record<string, NodeRun>;
}

export const ACTIVE: ReadonlySet<RunState> = new Set(['queued', 'running']);

/**
 * Run `id` as it starts, keeping what `previous` showed of the nodes the
 * workflow still has (`kept`).
 */
export function started(
  id: string,
  state: RunState = 'queued',
  previous: RunView | null = null,
  kept: ReadonlySet<string> = new Set(),
): RunView {
  const shown = previous ? {...previous.before, ...previous.nodes} : {};
  const before = Object.fromEntries(
    Object.entries(shown).filter(([node]) => kept.has(node)),
  );
  return {id, state, nodes: {}, seq: 0, before};
}

/** The run once an entry is read; the same object when it changes nothing. */
export function apply(view: RunView, entry: Entry): RunView {
  if (!entry.live && entry.seq <= view.seq) return view;
  const seq = entry.live ? view.seq : entry.seq;
  const event = entry.event;
  if (event.type === 'run') {
    return {...view, seq, state: event.state, error: event.error};
  }
  const before = view.nodes[event.node];
  const now: NodeRun = entry.live
    ? {
        state: 'running',
        progress: event.progress ?? before?.progress,
        text: event.text ?? before?.text,
        preview: event.preview ?? before?.preview,
      }
    : {
        state: event.state,
        run: view.id,
        preview: before?.preview,
        outputs: event.outputs,
        notes: event.notes,
        error: event.error,
      };
  return {...view, seq, nodes: {...view.nodes, [event.node]: now}};
}
