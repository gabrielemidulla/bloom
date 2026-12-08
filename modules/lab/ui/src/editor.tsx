/**
 * A workflow open on the canvas: edited in place, saved as it changes,
 * run whole or up to a node, and followed while it runs, here or after
 * the page was closed and opened again. On a phone its nodes are a list of
 * steps first, and the canvas a second view.
 */

import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  Popover,
  PopoverContent,
  PopoverTrigger,
  Segmented,
  StatusDot,
  Tooltip,
} from '@bloom/ui';
import {usePhoneWidth} from '@bloom/ui/chat';
import {useBloom} from '@bloom/ui/react';
import {
  Background,
  BackgroundVariant,
  type Edge,
  getViewportForBounds,
  type IsValidConnection,
  type Rect,
  type Node as FlowNode,
  type OnNodesChange,
  Panel,
  ReactFlow,
  ReactFlowProvider,
  useNodesInitialized,
  useReactFlow,
  type Viewport,
  type XYPosition,
} from '@xyflow/react';
import {
  CircleHelpIcon,
  LayoutListIcon,
  ListIcon,
  MaximizeIcon,
  MinusIcon,
  PlayIcon,
  PlusIcon,
  Redo2Icon,
  SquareIcon,
  Undo2Icon,
  WorkflowIcon,
} from 'lucide-react';
import {
  type RefObject,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';

import {AddNode} from './add';
import {
  cancelRun,
  getPainter,
  getWorkflow,
  type InvalidWorkflow,
  listLoras,
  type Loras,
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
  arrange,
  connect,
  duplicate,
  LEGEND,
  makeRoom,
  move,
  order,
  outputType,
  passesOn,
  refusal,
  removeNodes,
  setInput,
  type Socket,
  toClassic,
  wires,
} from './graph';
import {type Change, type Lab, LabContext} from './lab';
import {NodeCard, socketColour, SocketMark} from './node';
import {dataUrlOf, Picture} from './picture';
import {codeOf, say} from './problems';
import {ACTIVE, apply, type RunView, started} from './run';
import {readEntries} from './stream';

const NODE_TYPES = {lab: NodeCard};
/** A node's width on the canvas, `w-72`. */
const NODE_WIDTH = 288;
/** How far apart nodes added one after another land. */
const STAGGER = 24;
/** The canvas's margin around the graph, in screen pixels. */
const MARGIN = 32;
/**
 * Smaller than this, a node's text is hard to read: the graph opens at 1.
 * A converted Generate image, four columns, still fits a laptop's canvas.
 */
const LEAST_FITTED_ZOOM = 0.85;
/** The gap between nodes a conversion stacks in a column. */
const GAP = 32;
const MIN_ZOOM = 0.2;
const MAX_ZOOM = 1.5;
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
  // A change of how the canvas looks, no step of undo: kept as undo and
  // redo move through the others.
  const keep = useCallback((update: (doc: WorkflowIn) => WorkflowIn) => {
    setHistory(now => {
      const next = update(now.present);
      if (next === now.present) return now;
      return {
        ...now,
        past: now.past.map(update),
        present: next,
        future: now.future.map(update),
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
  return {history, change, keep, undo, redo};
}

/**
 * A run as its log tells it, from the start: what a run did is read again
 * on opening, and a dropped stream resumes after the last saved event.
 * A run started here keeps what the one before showed of the nodes `doc`
 * still has, until each shows anew.
 */
function useRunView(run: Run | null, doc: WorkflowIn): RunView | null {
  const bloom = useBloom();
  const [view, setView] = useState<RunView | null>(null);
  const last = useRef<RunView | null>(null);
  const nodes = useRef(doc.nodes);
  nodes.current = doc.nodes;
  const id = run?.id;
  const state = run?.state;
  useEffect(() => {
    if (!id) {
      setView(null);
      return;
    }
    let left = false;
    let reading: AbortController | undefined;
    const kept = new Set(Object.keys(nodes.current ?? {}));
    let current = started(id, state, last.current, kept);
    last.current = current;
    setView(current);

    async function follow() {
      let wait = RECONNECT_MS;
      while (!left) {
        await shown();
        if (left) return;
        reading = new AbortController();
        try {
          // By hand rather than the generated `streamRunEvents`: this
          // resumes after the last saved event and backs off between tries.
          const response = await bloom.fetch(
            `/runs/${id}/events?after=${current.seq}`,
            {signal: reading.signal, headers: {Accept: 'text/event-stream'}},
          );
          if (response.status === 404) return;
          if (response.ok) {
            for await (const entry of readEntries(response)) {
              wait = RECONNECT_MS;
              current = apply(current, entry);
              last.current = current;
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

/**
 * Places the graph once, when its nodes are measured: fitted when it fits
 * at a readable size, else at full size from its top-left corner. Later
 * growth leaves the view where the person put it.
 */
function Placement({box}: {box: RefObject<HTMLDivElement | null>}) {
  const flow = useReactFlow();
  const measured = useNodesInitialized();
  const placed = useRef(false);
  useEffect(() => {
    if (placed.current || !measured || !box.current) return;
    placed.current = true;
    const nodes = flow.getNodes();
    if (!nodes.length) return;
    void flow.setViewport(viewOf(flow.getNodesBounds(nodes), box.current));
  }, [box, flow, measured]);
  return null;
}

/**
 * A view of an area of the graph: fitted when it fits at a readable size,
 * else at full size from its top-left corner, to be panned.
 */
function viewOf(bounds: Rect, box: HTMLElement): Viewport {
  const {width, height} = box.getBoundingClientRect();
  const fitted = getViewportForBounds(
    bounds,
    width,
    height,
    MIN_ZOOM,
    1,
    `${MARGIN}px`,
  );
  return fitted.zoom >= LEAST_FITTED_ZOOM
    ? fitted
    : {x: MARGIN - bounds.x, y: MARGIN - bounds.y, zoom: 1};
}

function Legend() {
  return (
    <Popover>
      <Tooltip label="Socket colours">
        <PopoverTrigger asChild>
          <Button variant="ghost" size="icon-sm" aria-label="Socket colours">
            <CircleHelpIcon />
          </Button>
        </PopoverTrigger>
      </Tooltip>
      <PopoverContent side="top" align="start" className="w-auto p-3">
        <ul
          aria-label="Socket colours"
          className="grid grid-cols-2 gap-x-5 gap-y-2"
        >
          {Object.entries(LEGEND).map(([type, label]) => (
            <li key={type} className="flex items-center gap-2 text-caption">
              <SocketMark type={type as Socket} />
              {label}
            </li>
          ))}
        </ul>
      </PopoverContent>
    </Popover>
  );
}

/**
 * Zoom in, out and to fit, and what the sockets' colours mean: the canvas's
 * own controls, in a pill.
 */
function Zoom() {
  const flow = useReactFlow();
  const buttons = [
    {label: 'Zoom in', Icon: PlusIcon, act: () => flow.zoomIn()},
    {label: 'Zoom out', Icon: MinusIcon, act: () => flow.zoomOut()},
    {
      label: 'Fit to screen',
      Icon: MaximizeIcon,
      // Never smaller than can be read: the rest is a pan away.
      act: () =>
        flow.fitView({
          padding: `${MARGIN}px`,
          minZoom: LEAST_FITTED_ZOOM,
          maxZoom: 1,
        }),
    },
  ];
  return (
    <Panel
      position="bottom-left"
      role="group"
      aria-label="Zoom"
      className="flex gap-0.5 rounded-full border bg-card p-1 shadow-(--shadow-raised)"
    >
      {buttons.map(({label, Icon, act}) => (
        <Tooltip key={label} label={label}>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={label}
            onClick={() => void act()}
          >
            <Icon />
          </Button>
        </Tooltip>
      ))}
      <Legend />
    </Panel>
  );
}

type View = 'steps' | 'graph';
const VIEWS = [
  {value: 'steps', label: 'Steps', icon: ListIcon},
  {value: 'graph', label: 'Graph', icon: WorkflowIcon},
] as const;

function Canvas({
  id,
  initial,
  revision: initialRevision,
  lastRun,
  types,
  onReload,
}: {
  id: string;
  initial: WorkflowIn;
  revision: number;
  lastRun: Run | null;
  types: NodeType[];
  onReload: () => void;
}) {
  const bloom = useBloom();
  const phone = usePhoneWidth(document.documentElement);
  const flow = useReactFlow();
  const byType = useMemo(
    () => new Map(types.map(type => [type.type, type])),
    [types],
  );
  const {history, change, keep, undo, redo} = useHistory(initial);
  const doc = history.present;
  const [nodes, setNodes] = useState<FlowNode[]>(() =>
    flowNodes(initial, byType, []),
  );
  const [selectedEdges, setSelectedEdges] = useState<Set<string>>(new Set());
  const [painter, setPainter] = useState<Painter | null>(null);
  const [loras, setLoras] = useState<Loras | null>();
  // The graph is drawn once the painter says which rows its nodes have,
  // so it is placed at its full height.
  const [painterKnown, setPainterKnown] = useState(false);
  const [phoneView, setPhoneView] = useState<View>('steps');
  const graph = !phone || phoneView === 'graph';
  const box = useRef<HTMLDivElement>(null);
  const revision = useRef(initialRevision);
  // Saved elsewhere since this page loaded: nothing more is saved here.
  const [changedElsewhere, setChangedElsewhere] = useState(false);
  const stale = useRef(false);
  const [run, setRun] = useState<Run | null>(lastRun);
  const view = useRunView(run, doc);
  const [problems, setProblems] = useState<Record<string, Problem[]>>({});
  const [adding, setAdding] = useState(false);
  // Where a node chosen from the menu goes, when the canvas was clicked.
  const addAt = useRef<XYPosition | null>(null);
  const [viewing, setViewing] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [results, setResults] = useState(false);
  // Nodes a conversion made, to stack once the canvas has measured them.
  const [arranging, setArranging] = useState<string[]>([]);
  const running = view !== null && ACTIVE.has(view.state);
  const made = madeBy(doc, view);

  useEffect(() => {
    getPainter()
      .then(setPainter, () => setPainter(null))
      .finally(() => setPainterKnown(true));
  }, []);

  // Listed again on coming back, as from adding one in Models › Find. A
  // failed relisting keeps a list that worked.
  useEffect(() => {
    const list = () =>
      void listLoras().then(setLoras, () => setLoras(before => before ?? null));
    list();
    window.addEventListener('focus', list);
    return () => window.removeEventListener('focus', list);
  }, []);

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

  // A failed node grows by what it says; the nodes below it make room.
  const failed = Object.entries(view?.nodes ?? {})
    .filter(([, run]) => run.state === 'failed' && run.error)
    .map(([id]) => id)
    .join(' ');
  const sizes = nodes
    .map(node => `${node.id}:${node.measured?.height ?? 0}`)
    .join(' ');
  useEffect(() => {
    setNodes(before => {
      const heights = new Map(
        before.map(node => [node.id, node.measured?.height ?? 0]),
      );
      const grown = new Set(failed ? failed.split(' ') : []);
      const places = makeRoom(doc, heights, grown, NODE_WIDTH, GAP);
      let moved = false;
      const next = before.map(node => {
        const at = places.get(node.id);
        if (!at || (at.x === node.position.x && at.y === node.position.y)) {
          return node;
        }
        moved = true;
        return {...node, position: at};
      });
      return moved ? next : before;
    });
    // The workflow's places are read through `layout`.
  }, [layout, failed, sizes]);

  // What stopped the last run from starting is said until the next change.
  useEffect(() => setProblems({}), [doc]);

  // Saved a moment after each change, and before a run.
  const saved = useRef(initial);
  const latest = useRef(doc);
  latest.current = doc;
  const queue = useRef<Promise<boolean>>(Promise.resolve(true));
  const changed = useCallback(() => {
    stale.current = true;
    setChangedElsewhere(true);
  }, []);
  const save = useCallback((): Promise<boolean> => {
    queue.current = queue.current.then(async () => {
      const next = latest.current;
      if (stale.current) return false;
      if (next === saved.current) return true;
      try {
        const found = await updateWorkflow({
          workflow_id: id,
          workflowUpdate: {...next, revision: revision.current},
        });
        revision.current = found.revision;
        saved.current = next;
        return true;
      } catch (error) {
        if (codeOf(error) === 'workflow_changed') changed();
        else {
          bloom.toast(
            say(error, 'Could not save the workflow. Try again.'),
            'error',
          );
        }
        return false;
      } finally {
        setSaving(latest.current !== saved.current);
      }
    });
    return queue.current;
  }, [bloom, id, changed]);
  useEffect(() => {
    if (doc === saved.current || stale.current) return;
    setSaving(true);
    const timer = setTimeout(() => void save(), SAVE_AFTER_MS);
    return () => clearTimeout(timer);
  }, [doc, save]);
  // Leaving saves what is left.
  useEffect(() => () => void save(), [save]);

  async function start(to?: string) {
    if (!(await save())) return;
    try {
      setRun(
        await startRun({
          workflow_id: id,
          runIn: {to: to ?? null, revision: revision.current},
        }),
      );
    } catch (error) {
      if (codeOf(error) === 'workflow_changed') return changed();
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

  /** Opens the menu of nodes, to add one where the canvas was clicked. */
  function openMenuAt(event: React.MouseEvent | MouseEvent) {
    event.preventDefault();
    addAt.current = flow.screenToFlowPosition({
      x: event.clientX,
      y: event.clientY,
    });
    setAdding(true);
  }

  function add(type: NodeType) {
    setAdding(false);
    // Where the canvas was clicked, its corner at the pointer, as in
    // ComfyUI. Else on the canvas, a third of the way down its middle, or
    // under the list of steps, below the lowest node; staggered so nodes
    // added one after another do not hide each other.
    const crowd = (Object.keys(doc.nodes ?? {}).length % 5) * STAGGER;
    const area = box.current?.getBoundingClientRect();
    const middle = graph
      ? flow.screenToFlowPosition({
          x: (area?.left ?? 0) + (area?.width ?? 0) / 2,
          y: (area?.top ?? 0) + (area?.height ?? 0) / 3,
        })
      : {
          x: NODE_WIDTH / 2,
          y: Math.max(
            0,
            ...Object.values(doc.nodes ?? {}).map(node => node.ui?.y ?? 0),
          ),
        };
    const at = addAt.current ?? {
      x: middle.x - NODE_WIDTH / 2 + crowd,
      y: middle.y + crowd,
    };
    let made = '';
    change(now => {
      const [next, nodeId] = addNode(now, type, at);
      made = nodeId;
      return next;
    });
    requestAnimationFrame(() => {
      const added = document.querySelector<HTMLElement>(
        graph
          ? `.react-flow__node[data-id="${made}"]`
          : `[data-step="${made}"]`,
      );
      // The canvas pans itself: scrolling it as a page would shift what
      // it draws from where it takes pointers.
      if (!graph) added?.scrollIntoView({block: 'nearest'});
      added?.focus({preventScroll: graph});
    });
  }

  const lab: Lab = {
    doc,
    types: byType,
    painter,
    loras,
    run: view,
    problems,
    change,
    keep,
    runTo: node => void start(node),
    duplicate: node => change(now => duplicate(now, node)[0]),
    remove: node => change(now => removeNodes(now, [node])),
    convert: node => {
      const next = toClassic(doc, node, byType);
      change(() => next, `convert ${node}`);
      setArranging([
        node,
        ...Object.keys(next.nodes ?? {}).filter(each => !doc.nodes?.[each]),
      ]);
    },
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
    // Through a Reroute, what it passes on.
    const type =
      outputType(doc, byType, {from: wire.from, output: wire.output}) ?? 'text';
    const selected = selectedEdges.has(edgeId);
    return {
      id: edgeId,
      // A wire is its source socket's colour, and says its type to tests.
      style: {
        ...socketColour(type),
        stroke: 'var(--socket)',
        strokeWidth: selected ? 3 : 2,
      },
      domAttributes: {'data-socket': type} as Edge['domAttributes'],
      source: wire.from,
      sourceHandle: wire.output,
      target: wire.to,
      targetHandle: wire.input,
      selected,
      animated: view?.nodes[wire.from]?.state === 'running',
      ariaLabel: `From “${wire.from}” to ${wire.input} of “${wire.to}”`,
    };
  });

  // Once measured, a conversion's nodes are stacked a gap apart, in the
  // same undo as the conversion, and brought into view.
  useEffect(() => {
    if (!arranging.length) return;
    const heights = new Map<string, number>();
    for (const node of nodes) {
      const height = node.measured?.height;
      if (height && arranging.includes(node.id)) heights.set(node.id, height);
    }
    if (heights.size < arranging.length) return;
    setArranging([]);
    const next = arrange(doc, heights, GAP);
    change(() => next, `convert ${arranging[0]}`);
    const placed = arranging.map(each => next.nodes![each].ui!);
    const left = Math.min(...placed.map(at => at.x ?? 0));
    const top = Math.min(...placed.map(at => at.y ?? 0));
    const right = Math.max(...placed.map(at => (at.x ?? 0) + NODE_WIDTH));
    const bottom = Math.max(
      ...arranging.map(
        each => (next.nodes![each].ui!.y ?? 0) + heights.get(each)!,
      ),
    );
    if (box.current) {
      void flow.setViewport(
        viewOf(
          {x: left, y: top, width: right - left, height: bottom - top},
          box.current,
        ),
      );
    }
  }, [arranging, nodes, doc, change, flow]);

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
      // One run at a time from here: the page follows the one it started.
      else if (key === 'enter' && !running) void start();
      else return;
      event.preventDefault();
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  const empty = Object.keys(doc.nodes ?? {}).length === 0;
  const runButton = running ? (
    <Button variant="secondary" onClick={() => void cancel()}>
      <SquareIcon />
      Stop
    </Button>
  ) : (
    <Button disabled={empty || changedElsewhere} onClick={() => void start()}>
      <PlayIcon />
      Run
    </Button>
  );
  return (
    <LabContext.Provider value={lab}>
      <div className="flex h-dvh flex-col bg-background">
        <header className="flex shrink-0 items-center gap-1 border-b px-2 py-2 sm:gap-2 sm:px-4">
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
            {changedElsewhere ? 'Not saved' : saving ? 'Saving…' : 'Saved'}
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
          {made.length > 0 && graph && (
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
          <Button
            variant="secondary"
            size={phone ? 'icon' : 'default'}
            aria-label="Add a node"
            onClick={() => {
              addAt.current = null;
              setAdding(true);
            }}
          >
            <PlusIcon />
            {!phone && 'Add a node'}
          </Button>
          <AddNode
            types={types}
            open={adding}
            onOpenChange={setAdding}
            onAdd={add}
          />
          {!phone && runButton}
        </header>
        <div ref={box} className="relative min-h-0 flex-1 bg-frame">
          {!graph ? (
            <ol
              aria-label="Steps, in the order a run takes them"
              className="flex h-full flex-col gap-3 overflow-y-auto p-4"
            >
              {/* A Reroute is no step: its wire's end names what feeds it. */}
              {order(doc)
                .filter(nodeId => !passesOn(doc, byType, nodeId))
                .map(nodeId => (
                  <li
                    key={nodeId}
                    data-step={nodeId}
                    tabIndex={-1}
                    className="rounded-(--radius-card) outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    <NodeCard id={nodeId} sockets={false} />
                  </li>
                ))}
            </ol>
          ) : (
            painterKnown && (
              <ReactFlow
                nodes={nodes}
                edges={edges}
                nodeTypes={NODE_TYPES}
                // Wires stay behind every node, selected or not: a raised
                // wire would run across another node's labels. A selected
                // node still comes to the front, so none is out of reach.
                elevateEdgesOnSelect={false}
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
                onReconnect={(old, connection) =>
                  change(now =>
                    connect(
                      setInput(
                        now,
                        old.target,
                        old.targetHandle ?? '',
                        undefined,
                      ),
                      {
                        from: connection.source,
                        output: connection.sourceHandle ?? '',
                        to: connection.target,
                        input: connection.targetHandle ?? '',
                      },
                    ),
                  )
                }
                onReconnectEnd={(_, edge, __, state) => {
                  if (state.isValid) return;
                  change(now =>
                    setInput(
                      now,
                      edge.target,
                      edge.targetHandle ?? '',
                      undefined,
                    ),
                  );
                }}
                isValidConnection={isValidConnection}
                // As in ComfyUI, right-click or double-click on the empty
                // canvas opens the menu of nodes, to add one there.
                onPaneContextMenu={openMenuAt}
                onDoubleClick={event => {
                  const target = event.target as Element;
                  if (target.classList.contains('react-flow__pane')) {
                    openMenuAt(event);
                  }
                }}
                zoomOnDoubleClick={false}
                deleteKeyCode={['Backspace', 'Delete']}
                minZoom={MIN_ZOOM}
                maxZoom={MAX_ZOOM}
                proOptions={{hideAttribution: true}}
                ariaLabelConfig={{
                  'node.a11yDescription.default':
                    'Press Enter or Space to select a node, Delete to remove it. Arrows move it.',
                  'edge.a11yDescription.default':
                    'Press Enter or Space to select a connection, Delete to remove it.',
                }}
              >
                <Background
                  variant={BackgroundVariant.Dots}
                  gap={STAGGER}
                  size={1.5}
                />
                <Placement box={box} />
                <Zoom />
              </ReactFlow>
            )
          )}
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
          {changedElsewhere ? (
            <div
              role="alert"
              className="absolute inset-x-4 top-4 z-10 mx-auto flex max-w-md flex-col gap-3 rounded-(--radius-card) border bg-card px-4 py-3 shadow-(--shadow-raised)"
            >
              <p>
                This workflow was changed elsewhere, in another tab or on the
                list of workflows. What you changed here since is not saved.
              </p>
              <Button className="self-start" onClick={onReload}>
                Load the newer one
              </Button>
            </div>
          ) : (
            view?.state === 'failed' &&
            view.error && (
              <p
                role="alert"
                className="absolute inset-x-4 bottom-4 z-10 mx-auto max-w-md rounded-(--radius-card) border bg-card px-4 py-3 text-destructive shadow-(--shadow-raised) sm:left-auto"
              >
                {view.error.detail}
              </p>
            )
          )}
        </div>
        {phone && (
          <div className="flex shrink-0 items-center gap-2 border-t bg-background px-4 pt-3 pb-[max(--spacing(3),env(safe-area-inset-bottom))]">
            <Segmented
              aria-label="View"
              options={VIEWS}
              value={phoneView}
              onChange={setPhoneView}
              className="flex-1"
            />
            {runButton}
          </div>
        )}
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

interface Loaded {
  doc: WorkflowIn;
  revision: number;
  run: Run | null;
}

export function Editor({id, types}: {id: string; types: NodeType[]}) {
  const bloom = useBloom();
  const [loaded, setLoaded] = useState<Loaded>();
  const load = useCallback(() => {
    getWorkflow({workflow_id: id}).then(
      found =>
        setLoaded({
          doc: {name: found.name, nodes: found.nodes ?? {}},
          revision: found.revision,
          run: found.last_run,
        }),
      () => {
        bloom.toast('That workflow is no longer here.', 'error');
        bloom.navigate('/', {replace: true});
      },
    );
  }, [bloom, id]);
  useEffect(load, [load]);
  if (!loaded) return null;
  return (
    <ReactFlowProvider>
      <Canvas
        // A newer revision loaded is a new canvas, its history its own.
        key={loaded.revision}
        id={id}
        initial={loaded.doc}
        revision={loaded.revision}
        lastRun={loaded.run}
        types={types}
        onReload={load}
      />
    </ReactFlowProvider>
  );
}
