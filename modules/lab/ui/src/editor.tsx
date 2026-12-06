/**
 * A workflow open on the canvas: edited in place, saved as it changes,
 * run whole or up to a node, and followed while it runs, here or after
 * the page was closed and opened again.
 */

import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  StatusDot,
  Tooltip,
} from '@bloom/ui';
import {usePhoneWidth} from '@bloom/ui/chat';
import {useBloom} from '@bloom/ui/react';
import {
  Background,
  Controls,
  type Edge,
  type IsValidConnection,
  type Node as FlowNode,
  type OnNodesChange,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
} from '@xyflow/react';
import {
  ArrowLeftIcon,
  LayoutListIcon,
  PlayIcon,
  PlusIcon,
  Redo2Icon,
  SquareIcon,
  Undo2Icon,
} from 'lucide-react';
import {useCallback, useEffect, useMemo, useRef, useState} from 'react';

import {AddNode} from './add';
import {
  cancelRun,
  getPainter,
  getWorkflow,
  type InvalidWorkflow,
  type NodeType,
  type Painter,
  type Problem,
  type Run,
  startRun,
  updateWorkflow,
  uploadPicture,
  type WorkflowIn,
} from './api';
import {
  addNode,
  connect,
  duplicate,
  move,
  refusal,
  removeNodes,
  setInput,
  wires,
} from './graph';
import {type Change, type Lab, LabContext} from './lab';
import {NodeCard} from './node';
import {dataUrlOf, Picture} from './picture';
import {say} from './problems';
import {ACTIVE, apply, type RunView, started} from './run';
import {readEntries} from './stream';

const NODE_TYPES = {lab: NodeCard};
const SAVE_AFTER_MS = 600;
const MERGE_MS = 1500;
const RECONNECT_MS = 1000;
const RECONNECT_MAX_MS = 15_000;

const sleep = (ms: number) => new Promise(resolve => setTimeout(resolve, ms));

/** Resolves once the page is on screen. */
const shown = () =>
  new Promise<void>(resolve => {
    if (document.visibilityState === 'visible') return resolve();
    const onChange = () => {
      if (document.visibilityState !== 'visible') return;
      document.removeEventListener('visibilitychange', onChange);
      resolve();
    };
    document.addEventListener('visibilitychange', onChange);
  });

interface History {
  past: WorkflowIn[];
  present: WorkflowIn;
  future: WorkflowIn[];
  /** What the last change was, to merge typing into one undo. */
  key?: string;
  at: number;
}

function useHistory(initial: WorkflowIn) {
  const [history, setHistory] = useState<History>({
    past: [],
    present: initial,
    future: [],
    at: 0,
  });
  const change: Change = useCallback((update, key) => {
    setHistory(now => {
      const next = update(now.present);
      if (next === now.present) return now;
      const at = Date.now();
      const merge =
        key !== undefined && key === now.key && at - now.at < MERGE_MS;
      return {
        past: merge ? now.past : [...now.past.slice(-99), now.present],
        present: next,
        future: [],
        key,
        at,
      };
    });
  }, []);
  const undo = useCallback(
    () =>
      setHistory(now =>
        now.past.length
          ? {
              past: now.past.slice(0, -1),
              present: now.past.at(-1)!,
              future: [now.present, ...now.future],
              at: 0,
            }
          : now,
      ),
    [],
  );
  const redo = useCallback(
    () =>
      setHistory(now =>
        now.future.length
          ? {
              past: [...now.past, now.present],
              present: now.future[0],
              future: now.future.slice(1),
              at: 0,
            }
          : now,
      ),
    [],
  );
  return {history, change, undo, redo};
}

/**
 * A run as its log tells it, from the start: what a run did is read again
 * on opening, and a dropped stream resumes after the last saved event.
 */
function useRunView(run: Run | null): RunView | null {
  const bloom = useBloom();
  const [view, setView] = useState<RunView | null>(null);
  const id = run?.id;
  const state = run?.state;
  useEffect(() => {
    if (!id) {
      setView(null);
      return;
    }
    let left = false;
    let reading: AbortController | undefined;
    let current = started(state);
    setView(current);

    async function follow() {
      let wait = RECONNECT_MS;
      while (!left) {
        await shown();
        if (left) return;
        reading = new AbortController();
        try {
          const response = await bloom.fetch(
            `/runs/${id}/events?after=${current.seq}`,
            {signal: reading.signal, headers: {Accept: 'text/event-stream'}},
          );
          if (response.status === 404) return;
          if (response.ok) {
            for await (const entry of readEntries(response)) {
              wait = RECONNECT_MS;
              current = apply(current, entry);
              setView(current);
            }
          }
        } catch {
          // Dropped, or let go of: it reconnects below.
        }
        if (left || !ACTIVE.has(current.state)) return;
        if (document.visibilityState === 'visible') {
          await sleep(wait);
          wait = Math.min(wait * 2, RECONNECT_MAX_MS);
        }
      }
    }

    const onVisibility = () => {
      if (document.visibilityState === 'hidden') reading?.abort();
    };
    document.addEventListener('visibilitychange', onVisibility);
    void follow();
    return () => {
      left = true;
      reading?.abort();
      document.removeEventListener('visibilitychange', onVisibility);
    };
    // A run's state at the start only seeds the view; its log says the rest.
  }, [bloom, id]);
  return view;
}

function flowNodes(
  doc: WorkflowIn,
  types: Map<string, NodeType>,
  before: FlowNode[],
): FlowNode[] {
  const kept = new Map(before.map(node => [node.id, node]));
  return Object.entries(doc.nodes ?? {}).map(([id, node]) => ({
    ...kept.get(id),
    id,
    type: 'lab',
    position: {x: node.ui?.x ?? 0, y: node.ui?.y ?? 0},
    data: {},
    ariaRole: 'group',
    ariaLabel: `${types.get(node.type)?.title ?? 'Node'} “${id}”`,
    dragHandle: undefined,
  }));
}

/** Where a workflow's nodes are, to place the canvas's again on a change. */
function layoutOf(doc: WorkflowIn): string {
  return Object.entries(doc.nodes ?? {})
    .map(([id, node]) => `${id}:${node.ui?.x ?? 0},${node.ui?.y ?? 0}`)
    .join(';');
}

function Viewer({
  picture,
  onClose,
}: {
  picture: string | null;
  onClose: () => void;
}) {
  return (
    <Dialog open={picture !== null} onOpenChange={open => !open && onClose()}>
      <DialogContent className="sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle>Picture</DialogTitle>
          <DialogDescription className="sr-only">
            The picture at full size.
          </DialogDescription>
        </DialogHeader>
        {picture && (
          <Picture
            id={picture}
            alt="The picture at full size"
            full
            className="max-h-[70dvh] w-full rounded-(--radius-item)"
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

/** What a run made, in the workflow's order: pictures, and answers. */
interface Made {
  node: string;
  pictures: string[];
  text: string | null;
}

function madeBy(doc: WorkflowIn, view: RunView | null): Made[] {
  if (!view) return [];
  return Object.entries(doc.nodes ?? {}).flatMap(([node, data]) => {
    const outputs = Object.values(view.nodes[node]?.outputs ?? {});
    const pictures = outputs.flatMap(each =>
      each.type === 'image' ? [each.id] : [],
    );
    const answer = outputs.find(each => each.type === 'text');
    const text =
      data.type === 'model.chat' && answer?.type === 'text'
        ? answer.value
        : null;
    return pictures.length || text ? [{node, pictures, text}] : [];
  });
}

/** What the last run made, in one list: the way to see it on a phone. */
function Results({
  open,
  made,
  onClose,
  onView,
}: {
  open: boolean;
  made: Made[];
  onClose: () => void;
  onView: (picture: string) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={next => !next && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Results</DialogTitle>
          <DialogDescription>What the last run made.</DialogDescription>
        </DialogHeader>
        {made.map(({node, pictures, text}) => (
          <section key={node} className="flex flex-col gap-2">
            <h3 className="font-mono text-caption text-muted-foreground">
              {node}
            </h3>
            {text && <p className="whitespace-pre-wrap">{text}</p>}
            {pictures.map(picture => (
              <button
                key={picture}
                type="button"
                aria-label={`Open the picture of “${node}”`}
                className="overflow-hidden rounded-(--radius-item) bg-muted"
                onClick={() => onView(picture)}
              >
                <Picture id={picture} alt="" className="max-h-80 w-full" />
              </button>
            ))}
          </section>
        ))}
      </DialogContent>
    </Dialog>
  );
}

function RunStatus({view}: {view: RunView | null}) {
  switch (view?.state) {
    case 'queued':
      return <StatusDot state="pending" label="Waiting" />;
    case 'running':
      return <StatusDot state="progress" label="Running" />;
    case 'failed':
      return <StatusDot state="failed" label="Failed" />;
    case 'cancelled':
      return <StatusDot state="off" label="Stopped" />;
    case 'interrupted':
      return <StatusDot state="warning" label="Cut short" />;
    default:
      return null;
  }
}

function Canvas({
  id,
  initial,
  lastRun,
  types,
}: {
  id: string;
  initial: WorkflowIn;
  lastRun: Run | null;
  types: NodeType[];
}) {
  const bloom = useBloom();
  const phone = usePhoneWidth(document.documentElement);
  const flow = useReactFlow();
  const byType = useMemo(
    () => new Map(types.map(type => [type.type, type])),
    [types],
  );
  const {history, change, undo, redo} = useHistory(initial);
  const doc = history.present;
  const [nodes, setNodes] = useState<FlowNode[]>(() =>
    flowNodes(initial, byType, []),
  );
  const [selectedEdges, setSelectedEdges] = useState<Set<string>>(new Set());
  const [painter, setPainter] = useState<Painter | null>(null);
  const [run, setRun] = useState<Run | null>(lastRun);
  const view = useRunView(run);
  const [problems, setProblems] = useState<Record<string, Problem[]>>({});
  const [adding, setAdding] = useState(false);
  const [viewing, setViewing] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [results, setResults] = useState(false);
  const running = view !== null && ACTIVE.has(view.state);
  const made = madeBy(doc, view);

  useEffect(() => {
    getPainter().then(setPainter, () => setPainter(null));
  }, []);

  useEffect(() => bloom.setTitle(doc.name), [bloom, doc.name]);
  useEffect(() => {
    bloom.setStatus(
      view?.state === 'running'
        ? {state: 'working'}
        : view?.state === 'queued'
          ? {state: 'queued'}
          : null,
    );
  }, [bloom, view?.state]);
  useEffect(() => () => bloom.setStatus(null), [bloom]);

  // The canvas places nodes where the workflow says, after an undo too.
  const layout = layoutOf(doc);
  useEffect(() => {
    setNodes(before => flowNodes(doc, byType, before));
    // Only where nodes are matters here; their values are read by each.
  }, [layout, byType]);

  // What stopped the last run from starting is said until the next change.
  useEffect(() => setProblems({}), [doc]);

  // Saved a moment after each change, and before a run.
  const saved = useRef(initial);
  const latest = useRef(doc);
  latest.current = doc;
  const queue = useRef<Promise<boolean>>(Promise.resolve(true));
  const save = useCallback((): Promise<boolean> => {
    queue.current = queue.current.then(async () => {
      const next = latest.current;
      if (next === saved.current) return true;
      try {
        await updateWorkflow({workflow_id: id, workflowIn: next});
        saved.current = next;
        return true;
      } catch (error) {
        bloom.toast(
          say(error, 'Could not save the workflow. Try again.'),
          'error',
        );
        return false;
      } finally {
        setSaving(latest.current !== saved.current);
      }
    });
    return queue.current;
  }, [bloom, id]);
  useEffect(() => {
    if (doc === saved.current) return;
    setSaving(true);
    const timer = setTimeout(() => void save(), SAVE_AFTER_MS);
    return () => clearTimeout(timer);
  }, [doc, save]);
  // Leaving saves what is left.
  useEffect(() => () => void save(), [save]);

  async function start(to?: string) {
    if (!(await save())) return;
    try {
      setRun(await startRun({workflow_id: id, runIn: {to: to ?? null}}));
    } catch (error) {
      const invalid = error as Partial<InvalidWorkflow> | undefined;
      const byNode: Record<string, Problem[]> = {};
      for (const problem of invalid?.errors ?? []) {
        (byNode[problem.node] ??= []).push(problem);
      }
      setProblems(byNode);
      bloom.toast(say(error, 'Could not start the run. Try again.'), 'error');
    }
  }

  async function cancel() {
    if (!run) return;
    try {
      await cancelRun({run_id: run.id});
    } catch {
      bloom.toast('Could not stop the run. Try again.', 'error');
    }
  }

  function add(type: NodeType) {
    setAdding(false);
    const box = document.querySelector('.react-flow')?.getBoundingClientRect();
    const centre = flow.screenToFlowPosition({
      x: (box?.left ?? 0) + (box?.width ?? 0) / 2,
      y: (box?.top ?? 0) + (box?.height ?? 0) / 3,
    });
    const crowd = Object.keys(doc.nodes ?? {}).length % 5;
    let made = '';
    change(now => {
      const [next, nodeId] = addNode(now, type, {
        x: centre.x - 144 + crowd * 24,
        y: centre.y + crowd * 24,
      });
      made = nodeId;
      return next;
    });
    requestAnimationFrame(() =>
      document
        .querySelector<HTMLElement>(`.react-flow__node[data-id="${made}"]`)
        ?.focus(),
    );
  }

  const lab: Lab = {
    doc,
    types: byType,
    painter,
    run: view,
    problems,
    change,
    runTo: node => void start(node),
    duplicate: node => change(now => duplicate(now, node)[0]),
    remove: node => change(now => removeNodes(now, [node])),
    upload: (node, input, file) =>
      void (async () => {
        try {
          const picture = await uploadPicture({
            pictureIn: {data: await dataUrlOf(file)},
          });
          change(now => setInput(now, node, input, picture.id));
        } catch (error) {
          bloom.toast(
            say(error, 'Could not add the picture. Try again.'),
            'error',
          );
        }
      })(),
    view: setViewing,
  };

  const edges: Edge[] = wires(doc).map(wire => {
    const edgeId = `${wire.to}.${wire.input}`;
    return {
      id: edgeId,
      source: wire.from,
      sourceHandle: wire.output,
      target: wire.to,
      targetHandle: wire.input,
      selected: selectedEdges.has(edgeId),
      animated: view?.nodes[wire.from]?.state === 'running',
      ariaLabel: `From “${wire.from}” to ${wire.input} of “${wire.to}”`,
    };
  });

  const onNodesChange: OnNodesChange = useCallback(changes => {
    setNodes(before => changes.applyTo(before));
  }, []);

  const isValidConnection: IsValidConnection = connection =>
    refusal(doc, byType, {
      from: connection.source,
      output: connection.sourceHandle ?? '',
      to: connection.target,
      input: connection.targetHandle ?? '',
    }) === null;

  // Undo and redo, unless a field is being typed in: it undoes its own.
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      const target = event.target as HTMLElement;
      if (target.closest('input, textarea, [contenteditable]')) return;
      if (!(event.metaKey || event.ctrlKey)) return;
      const key = event.key.toLowerCase();
      if (key === 'z' && !event.shiftKey) undo();
      else if ((key === 'z' && event.shiftKey) || key === 'y') redo();
      else if (key === 'enter') void start();
      else return;
      event.preventDefault();
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  const empty = Object.keys(doc.nodes ?? {}).length === 0;
  return (
    <LabContext.Provider value={lab}>
      <div className="flex h-dvh flex-col bg-background">
        <header className="flex shrink-0 items-center gap-1 border-b px-2 py-2 sm:gap-2 sm:px-4">
          <Button
            variant="ghost"
            size="icon"
            aria-label="All workflows"
            onClick={() => bloom.navigate('/')}
          >
            <ArrowLeftIcon />
          </Button>
          <input
            aria-label="Workflow name"
            value={doc.name}
            maxLength={200}
            className="min-w-0 flex-1 truncate rounded-(--radius-chip) bg-transparent px-2 py-1 font-medium outline-none hover:bg-accent focus-visible:bg-accent"
            onChange={event => {
              const name = event.target.value;
              change(now => ({...now, name}), 'name');
            }}
            onBlur={() => {
              if (!doc.name.trim())
                change(now => ({...now, name: 'Untitled workflow'}));
            }}
          />
          <span
            className="shrink-0 text-caption text-muted-foreground max-sm:sr-only"
            aria-live="polite"
          >
            {saving ? 'Saving…' : 'Saved'}
          </span>
          <RunStatus view={view} />
          <Tooltip label="Undo">
            <Button
              variant="ghost"
              size="icon"
              aria-label="Undo"
              disabled={!history.past.length}
              onClick={undo}
              className="max-sm:hidden"
            >
              <Undo2Icon />
            </Button>
          </Tooltip>
          <Tooltip label="Redo">
            <Button
              variant="ghost"
              size="icon"
              aria-label="Redo"
              disabled={!history.future.length}
              onClick={redo}
              className="max-sm:hidden"
            >
              <Redo2Icon />
            </Button>
          </Tooltip>
          {made.length > 0 && (
            <Button
              variant="ghost"
              size={phone ? 'icon' : 'default'}
              aria-label="Results"
              onClick={() => setResults(true)}
            >
              <LayoutListIcon />
              {!phone && 'Results'}
            </Button>
          )}
          <AddNode
            types={types}
            open={adding}
            onOpenChange={setAdding}
            onAdd={add}
          >
            <Button
              variant="secondary"
              size={phone ? 'icon' : 'default'}
              aria-label="Add a node"
            >
              <PlusIcon />
              {!phone && 'Add a node'}
            </Button>
          </AddNode>
          {running ? (
            <Button variant="secondary" onClick={() => void cancel()}>
              <SquareIcon />
              Stop
            </Button>
          ) : (
            <Button disabled={empty} onClick={() => void start()}>
              <PlayIcon />
              Run
            </Button>
          )}
        </header>
        <div className="relative min-h-0 flex-1">
          <ReactFlow
            nodes={nodes}
            edges={edges}
            nodeTypes={NODE_TYPES}
            onNodesChange={onNodesChange}
            onEdgesChange={changes => {
              const select = changes.getByType('select');
              if (!select.length) return;
              setSelectedEdges(before => {
                const next = new Set(before);
                for (const each of select) {
                  if (each.selected) next.add(each.id);
                  else next.delete(each.id);
                }
                return next;
              });
            }}
            onNodeDragStop={(_, __, dragged) =>
              change(now =>
                move(
                  now,
                  dragged.map(node => [node.id, node.position]),
                ),
              )
            }
            onConnect={connection =>
              change(now =>
                connect(now, {
                  from: connection.source,
                  output: connection.sourceHandle ?? '',
                  to: connection.target,
                  input: connection.targetHandle ?? '',
                }),
              )
            }
            onDelete={({nodes: gone, edges: cut}) =>
              change(now =>
                cut.reduce(
                  (next, edge) =>
                    setInput(
                      next,
                      edge.target,
                      edge.targetHandle ?? '',
                      undefined,
                    ),
                  removeNodes(
                    now,
                    gone.map(node => node.id),
                  ),
                ),
              )
            }
            isValidConnection={isValidConnection}
            deleteKeyCode={['Backspace', 'Delete']}
            fitView
            fitViewOptions={{padding: '32px', maxZoom: 1}}
            minZoom={0.2}
            maxZoom={1.5}
            proOptions={{hideAttribution: true}}
            ariaLabelConfig={{
              'node.a11yDescription.default':
                'Press Enter or Space to select a node, Delete to remove it. Arrows move it.',
              'edge.a11yDescription.default':
                'Press Enter or Space to select a connection, Delete to remove it.',
              'controls.ariaLabel': 'Canvas controls',
            }}
          >
            <Background gap={24} size={1.5} />
            <Controls showInteractive={false} position="bottom-left" />
          </ReactFlow>
          {empty && (
            <div className="pointer-events-none absolute inset-0 flex items-center justify-center p-6">
              <div className="pointer-events-auto max-w-xs text-center">
                <h2 className="font-medium">Nothing here yet</h2>
                <p className="mt-1 text-muted-foreground">
                  Add a node, then wire its outputs into other nodes’ inputs.
                </p>
              </div>
            </div>
          )}
          {view?.state === 'failed' && view.error && (
            <p
              role="alert"
              className="absolute inset-x-4 bottom-4 z-10 mx-auto max-w-md rounded-(--radius-card) border bg-card px-4 py-3 text-destructive shadow-(--shadow-raised) sm:left-auto"
            >
              {view.error.detail}
            </p>
          )}
        </div>
        <Results
          open={results}
          made={made}
          onClose={() => setResults(false)}
          onView={picture => {
            setResults(false);
            setViewing(picture);
          }}
        />
        <Viewer picture={viewing} onClose={() => setViewing(null)} />
      </div>
    </LabContext.Provider>
  );
}

export function Editor({id, types}: {id: string; types: NodeType[]}) {
  const bloom = useBloom();
  const [loaded, setLoaded] = useState<{doc: WorkflowIn; run: Run | null}>();
  useEffect(() => {
    getWorkflow({workflow_id: id}).then(
      found =>
        setLoaded({
          doc: {name: found.name, nodes: found.nodes ?? {}},
          run: found.last_run,
        }),
      () => {
        bloom.toast('That workflow is no longer here.', 'error');
        bloom.navigate('/', {replace: true});
      },
    );
  }, [bloom, id]);
  if (!loaded) return null;
  return (
    <ReactFlowProvider>
      <Canvas id={id} initial={loaded.doc} lastRun={loaded.run} types={types} />
    </ReactFlowProvider>
  );
}
