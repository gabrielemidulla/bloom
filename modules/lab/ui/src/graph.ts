/**
 * A workflow as the canvas edits it: pure changes to the saved document,
 * and the rules a connection must keep (the same as the module's check).
 */

import type {
  ImageOutput,
  InputSpec,
  Link,
  Lora,
  Loras,
  Node,
  NodeType,
  Painter,
  WorkflowIn,
} from './api';

export type Socket = NonNullable<InputSpec['type']>;
/** What an input holds: a link, or a value set on the node. */
export type Value = Link | string | number | null;

const FIELD = /\{([a-z][a-z0-9_]{0,31})\}/g;

export function isLink(value: unknown): value is Link {
  return typeof value === 'object' && value !== null && 'from' in value;
}

/** The fields a template names, in order, each once. */
export function templateFields(template: unknown): string[] {
  if (typeof template !== 'string') return [];
  return [...new Set([...template.matchAll(FIELD)].map(match => match[1]))];
}

/** A node's inputs, its template's fields included, as the module has them. */
export function inputsOf(node: Node, type: NodeType): InputSpec[] {
  const inputs = type.inputs ?? [];
  if (!type.template_fields) return inputs;
  const named = new Set(inputs.map(input => input.name));
  const fields = templateFields(node.inputs?.template)
    .filter(name => !named.has(name))
    .map(name => ({name, label: name, type: 'text' as const, required: true}));
  return [...inputs, ...fields];
}

/**
 * Whether an output of one socket may feed an input of another. A Reroute
 * takes anything; one fed by nothing feeds anything until it is fed.
 */
export function connects(output: Socket, into: Socket): boolean {
  return (
    output === 'any' ||
    into === 'any' ||
    output === into ||
    (output === 'number' && into === 'text')
  );
}

/** Whether a node is a Reroute: it gives what it is given. */
export function passesOn(
  doc: WorkflowIn,
  types: Map<string, NodeType>,
  id: string,
): boolean {
  return types.get(doc.nodes?.[id]?.type ?? '')?.passes_on === true;
}

/**
 * The output a link takes from, through any Reroutes on its way, as a run
 * takes it; null when a Reroute on the way is fed by nothing.
 */
export function source(
  doc: WorkflowIn,
  types: Map<string, NodeType>,
  link: Link,
): Link | null {
  const seen = new Set<string>();
  let at = link;
  while (passesOn(doc, types, at.from)) {
    const given = doc.nodes?.[at.from]?.inputs?.input;
    if (!isLink(given) || seen.has(at.from)) return null;
    seen.add(at.from);
    at = given;
  }
  return at;
}

/**
 * The socket an output carries: a Reroute's is what it is fed, `any` while
 * it is fed by nothing. Undefined when there is no such output.
 */
export function outputType(
  doc: WorkflowIn,
  types: Map<string, NodeType>,
  link: Link,
): Socket | undefined {
  const found = source(doc, types, link);
  if (!found) return 'any';
  const node = doc.nodes?.[found.from];
  return types
    .get(node?.type ?? '')
    ?.outputs?.find(each => each.name === found.output)?.type;
}

/** The sockets a Reroute's output feeds, through any Reroutes after it. */
function fedSockets(
  doc: WorkflowIn,
  types: Map<string, NodeType>,
  id: string,
  seen: Set<string> = new Set(),
): Socket[] {
  if (seen.has(id)) return [];
  seen.add(id);
  return wires(doc)
    .filter(wire => wire.from === id)
    .flatMap(wire => {
      if (passesOn(doc, types, wire.to)) {
        return fedSockets(doc, types, wire.to, seen);
      }
      const node = doc.nodes?.[wire.to];
      const type = node && types.get(node.type);
      const input =
        type && inputsOf(node, type).find(each => each.name === wire.input);
      return input?.type ? [input.type] : [];
    });
}

/** Whether a node takes what an input's model feature needs. */
export function supported(input: InputSpec, painter: Painter | null): boolean {
  if (!input.feature) return true;
  if (!painter) return false;
  switch (input.feature) {
    case 'negative_prompt':
      return painter.negative_prompt ?? false;
    case 'steps':
      return Boolean(painter.max_steps);
    case 'cfg_scale':
      return Boolean(painter.max_cfg_scale);
    case 'guidance':
      return Boolean(painter.max_guidance);
    case 'sampler':
      return (painter.samplers ?? []).length > 1;
    case 'scheduler':
      return (painter.schedulers ?? []).length > 1;
    case 'init_image':
      return painter.init_image ?? false;
    case 'ref_images':
      return Number(/\d+$/.exec(input.name)?.[0]) <= (painter.ref_images ?? 0);
    default:
      return false;
  }
}

/** Whether `node` takes, through any number of links, from `source`. */
export function takesFrom(
  doc: WorkflowIn,
  node: string,
  source: string,
): boolean {
  const seen = new Set<string>();
  const stack = [node];
  while (stack.length) {
    const at = stack.pop()!;
    if (at === source) return true;
    if (seen.has(at)) continue;
    seen.add(at);
    for (const value of Object.values(doc.nodes?.[at]?.inputs ?? {})) {
      if (isLink(value)) stack.push(value.from);
    }
  }
  return false;
}

/** A connection, from an output to an input. */
export interface Wire {
  from: string;
  output: string;
  to: string;
  input: string;
}

/**
 * Why a connection cannot be made, in a few words for a screen reader and
 * a tooltip; null when it can.
 */
export function refusal(
  doc: WorkflowIn,
  types: Map<string, NodeType>,
  wire: Wire,
): string | null {
  const source = doc.nodes?.[wire.from];
  const target = doc.nodes?.[wire.to];
  if (!source || !target) return 'That node is gone.';
  const output = types
    .get(source.type)
    ?.outputs?.find(each => each.name === wire.output);
  const targetType = types.get(target.type);
  const input =
    targetType &&
    inputsOf(target, targetType).find(each => each.name === wire.input);
  if (!output || !input?.type) return 'That input cannot be connected.';
  const given =
    outputType(doc, types, {from: wire.from, output: wire.output}) ??
    output.type;
  if (!connects(given, input.type)) {
    return `${input.label} takes ${noun(input.type)}, not ${noun(given)}.`;
  }
  // A Reroute passes on what it is given, to what it already feeds.
  if (passesOn(doc, types, wire.to)) {
    const refused = fedSockets(doc, types, wire.to).find(
      socket => !connects(given, socket),
    );
    if (refused) {
      return `What it feeds takes ${noun(refused)}, not ${noun(given)}.`;
    }
  }
  if (takesFrom(doc, wire.from, wire.to)) {
    return 'That would make a loop.';
  }
  return null;
}

/**
 * What each socket's colour means, as ComfyUI colours them, in the
 * legend's order; the docs' colour table holds the same rows.
 */
export const LEGEND: Record<Exclude<Socket, 'any'>, string> = {
  model: 'Model',
  clip: 'CLIP',
  conditioning: 'Conditioning',
  latent: 'Latent',
  vae: 'VAE',
  image: 'Picture',
  mask: 'Mask',
  text: 'Text',
  number: 'Number',
};

const NOUNS: Record<Socket, string> = {
  text: 'text',
  number: 'a number',
  image: 'a picture',
  mask: 'a mask',
  model: 'a model',
  clip: 'a CLIP',
  vae: 'a VAE',
  conditioning: 'a conditioning',
  latent: 'a latent',
  any: 'anything',
};

export function noun(socket: Socket): string {
  return NOUNS[socket];
}

function withNode(doc: WorkflowIn, id: string, node: Node): WorkflowIn {
  return {...doc, nodes: {...doc.nodes, [id]: node}};
}

/** Sets an input to a value, or clears it with undefined. */
export function setInput(
  doc: WorkflowIn,
  id: string,
  input: string,
  value: Value | undefined,
): WorkflowIn {
  const node = doc.nodes?.[id];
  if (!node) return doc;
  const inputs = {...node.inputs};
  if (value === undefined || value === '') delete inputs[input];
  else inputs[input] = value;
  return withNode(doc, id, {...node, inputs});
}

/** Folds away the pictures a node shows under itself, or shows them. */
export function setPicturesHidden(
  doc: WorkflowIn,
  id: string,
  hidden: boolean,
): WorkflowIn {
  const node = doc.nodes?.[id];
  if (!node) return doc;
  const ui = {...node.ui};
  // Left out when shown, as the module saves it.
  if (hidden) ui.pictures_hidden = true;
  else delete ui.pictures_hidden;
  return withNode(doc, id, {...node, ui});
}

/**
 * The proportions of the picture a node samples, width over height, so its
 * place is kept before the first preview comes: a Generate image's size,
 * or what a KSampler's latent comes from (an Empty Latent Image or Upscale
 * Latent's size, or the picture a VAE Encode was given in this run).
 * Square when it cannot be told.
 */
export function drawnAspect(
  doc: WorkflowIn,
  id: string,
  types: Map<string, NodeType>,
  made: (link: Link) => ImageOutput | undefined,
): number {
  const sized = (node: Node) => {
    const side = (name: string) => {
      const set = node.inputs?.[name];
      if (typeof set === 'number' && set > 0) return set;
      const spec = types.get(node.type)?.inputs?.find(i => i.name === name);
      const value = spec?.field?.default;
      return typeof value === 'number' && value > 0 ? value : undefined;
    };
    const width = side('width') ?? side('height');
    const height = side('height') ?? width;
    return width && height ? width / height : 1;
  };
  const seen = new Set<string>();
  let at: string | undefined = id;
  while (at !== undefined && !seen.has(at)) {
    seen.add(at);
    const node: Node | undefined = doc.nodes?.[at];
    if (!node) break;
    const inputs: Record<string, Value> = node.inputs ?? {};
    if (types.get(node.type)?.passes_on) {
      at = isLink(inputs.input) ? inputs.input.from : undefined;
      continue;
    }
    switch (node.type) {
      case 'model.generate_image':
      case 'sd.empty_latent':
      case 'sd.latent_upscale':
        return sized(node);
      case 'sd.vae_encode':
      case 'sd.vae_encode_inpaint': {
        const picture = isLink(inputs.pixels) && made(inputs.pixels);
        return picture ? picture.width / picture.height : 1;
      }
    }
    const from: Value | undefined = inputs.latent_image ?? inputs.samples;
    at = isLink(from) ? from.from : undefined;
  }
  return 1;
}

export function connect(doc: WorkflowIn, wire: Wire): WorkflowIn {
  return setInput(doc, wire.to, wire.input, {
    from: wire.from,
    output: wire.output,
  });
}

/** The connections of a workflow, one per linked input. */
export function wires(doc: WorkflowIn): Wire[] {
  return Object.entries(doc.nodes ?? {}).flatMap(([to, node]) =>
    Object.entries(node.inputs ?? {}).flatMap(([input, value]) =>
      isLink(value)
        ? [{from: value.from, output: value.output, to, input}]
        : [],
    ),
  );
}

/** A new node's id: its type's last word, numbered when taken. */
export function freshId(doc: WorkflowIn, type: string): string {
  const base = (type.split('.').at(-1) ?? 'node').slice(0, 36);
  if (!doc.nodes?.[base]) return base;
  for (let count = 2; ; count++) {
    const id = `${base}_${count}`;
    if (!doc.nodes[id]) return id;
  }
}

export function addNode(
  doc: WorkflowIn,
  type: NodeType,
  at: {x: number; y: number},
): [WorkflowIn, string] {
  const id = freshId(doc, type.type);
  const node: Node = {
    type: type.type,
    version: type.version ?? 1,
    inputs: {},
    ui: {x: Math.round(at.x), y: Math.round(at.y)},
  };
  return [withNode(doc, id, node), id];
}

/** A copy of a node beside it, with its values and links into it. */
export function duplicate(doc: WorkflowIn, id: string): [WorkflowIn, string] {
  const node = doc.nodes?.[id];
  if (!node) return [doc, id];
  const copy = freshId(doc, node.type);
  const ui = {
    ...node.ui,
    x: (node.ui?.x ?? 0) + 40,
    y: (node.ui?.y ?? 0) + 40,
  };
  return [withNode(doc, copy, {...node, inputs: {...node.inputs}, ui}), copy];
}

/** Removes nodes, and every link from them. */
export function removeNodes(
  doc: WorkflowIn,
  ids: Iterable<string>,
): WorkflowIn {
  const gone = new Set(ids);
  const nodes: Record<string, Node> = {};
  for (const [id, node] of Object.entries(doc.nodes ?? {})) {
    if (gone.has(id)) continue;
    const inputs = Object.fromEntries(
      Object.entries(node.inputs ?? {}).filter(
        ([, value]) => !(isLink(value) && gone.has(value.from)),
      ),
    );
    nodes[id] = {...node, inputs};
  }
  return {...doc, nodes};
}

export function move(
  doc: WorkflowIn,
  places: Iterable<[string, {x: number; y: number}]>,
): WorkflowIn {
  const nodes = {...doc.nodes};
  for (const [id, {x, y}] of places) {
    const node = nodes[id];
    if (node) {
      const ui = {...node.ui, x: Math.round(x), y: Math.round(y)};
      nodes[id] = {...node, ui};
    }
  }
  return {...doc, nodes};
}

/**
 * The nodes in an order a run can take them, each after those feeding it,
 * for the phone's list of steps. Of the nodes ready at each step comes the
 * one read first on the canvas: leftmost, then highest. Converted nodes
 * are laid out as ComfyUI's, so they read loader, prompts, latent,
 * sampler, decode.
 */
export function order(doc: WorkflowIn): string[] {
  const nodes = doc.nodes ?? {};
  const waiting = new Map<string, number>();
  const feeds = new Map<string, string[]>();
  for (const [id, node] of Object.entries(nodes)) {
    const from = new Set(
      Object.values(node.inputs ?? {}).flatMap(value =>
        isLink(value) && nodes[value.from] && value.from !== id
          ? [value.from]
          : [],
      ),
    );
    waiting.set(id, from.size);
    for (const each of from) feeds.set(each, [...(feeds.get(each) ?? []), id]);
  }
  const rank = (id: string) => {
    const node = nodes[id];
    return [node.ui?.x ?? 0, node.ui?.y ?? 0];
  };
  const before = (a: string, b: string) => {
    const [left, right] = [rank(a), rank(b)];
    const at = left.findIndex((each, index) => each !== right[index]);
    return at === -1 ? false : left[at] < right[at];
  };
  const ready = [...waiting].flatMap(([id, count]) => (count ? [] : [id]));
  const done: string[] = [];
  while (ready.length) {
    const next = ready.reduce((best, each) =>
      before(each, best) ? each : best,
    );
    ready.splice(ready.indexOf(next), 1);
    done.push(next);
    for (const fed of feeds.get(next) ?? []) {
      const left = waiting.get(fed)! - 1;
      waiting.set(fed, left);
      if (left === 0) ready.push(fed);
    }
  }
  // A loop cannot be saved; were one there, its nodes still show.
  return [...done, ...Object.keys(nodes).filter(id => !done.includes(id))];
}

/**
 * Stacks nodes that share a column with a gap between them, top to bottom
 * as they are, by the heights they were measured at on the canvas.
 */
export function arrange(
  doc: WorkflowIn,
  heights: ReadonlyMap<string, number>,
  gap: number,
): WorkflowIn {
  const columns = new Map<number, [string, {x: number; y: number}][]>();
  for (const id of heights.keys()) {
    const ui = doc.nodes?.[id]?.ui;
    if (!ui) continue;
    const at = {x: ui.x ?? 0, y: ui.y ?? 0};
    columns.set(at.x, [...(columns.get(at.x) ?? []), [id, at]]);
  }
  const places: [string, {x: number; y: number}][] = [];
  for (const column of columns.values()) {
    column.sort(([, a], [, b]) => a.y - b.y);
    let y = column[0][1].y;
    for (const [id, at] of column) {
      places.push([id, {x: at.x, y}]);
      y += heights.get(id)! + gap;
    }
  }
  return move(doc, places);
}

/**
 * Where the canvas shows each node, so a node that grew (a failed one,
 * whose error it says) covers none below it: those under it in its
 * column, and those under them, move down to a gap below it. Only the
 * canvas moves them; the workflow keeps where they were put.
 */
export function makeRoom(
  doc: WorkflowIn,
  heights: ReadonlyMap<string, number>,
  grown: ReadonlySet<string>,
  width: number,
  gap: number,
): Map<string, {x: number; y: number}> {
  const places = new Map(
    Object.entries(doc.nodes ?? {}).map(([id, node]) => [
      id,
      {x: node.ui?.x ?? 0, y: node.ui?.y ?? 0},
    ]),
  );
  const pushing = new Set(grown);
  const top = [...places].sort(([, a], [, b]) => a.y - b.y);
  for (const [id, at] of top) {
    for (const other of pushing) {
      const above = places.get(other);
      const saved = doc.nodes?.[other]?.ui?.y ?? 0;
      if (!above || other === id || saved > (doc.nodes?.[id]?.ui?.y ?? 0)) {
        continue;
      }
      if (Math.abs(above.x - at.x) >= width) continue;
      const bottom = above.y + (heights.get(other) ?? 0) + gap;
      if (at.y < bottom) {
        at.y = bottom;
        pushing.add(id);
      }
    }
  }
  return places;
}

/** A picture node, simple or ComfyUI's, and what makes a mask of one. */
const PICTURE = new Set(['lab.picture', 'comfy.load_image']);
const TO_MASK = new Set(['lab.image_to_mask', 'comfy.image_to_mask']);

/**
 * What a node is for, where two of a kind need telling apart: the side of
 * a KSampler a CLIP Text Encode feeds, or `mask` for a Picture or Load
 * Image that only becomes a mask. Null for another node, or one that is
 * for neither or both.
 */
export function role(
  doc: WorkflowIn,
  id: string,
): 'positive' | 'negative' | 'mask' | null {
  const type = doc.nodes?.[id]?.type;
  const fed = wires(doc).filter(({from}) => from === id);
  if (PICTURE.has(type ?? '')) {
    return fed.length > 0 &&
      fed.every(({to}) => TO_MASK.has(doc.nodes?.[to]?.type ?? ''))
      ? 'mask'
      : null;
  }
  if (type !== 'sd.encode_prompt') return null;
  const sides = new Set(
    fed.flatMap(({to, input}): ('positive' | 'negative')[] =>
      doc.nodes?.[to]?.type === 'sd.sampler' &&
      (input === 'positive' || input === 'negative')
        ? [input]
        : [],
    ),
  );
  return sides.size === 1 ? [...sides][0] : null;
}

/** Generate image's settings, as the classic nodes' inputs name them. */
const CLASSIC = {
  positive: {text: 'prompt'},
  negative: {text: 'negative_prompt'},
  latent: {width: 'width', height: 'height'},
  guide: {guidance: 'guidance'},
  sampler: {
    seed: 'seed',
    steps: 'steps',
    cfg: 'cfg_scale',
    sampler_name: 'sampler',
    scheduler: 'scheduler',
  },
} as const;
/** The settings of Generate image the classic nodes say. */
const SAID = new Set<string>(
  Object.values(CLASSIC).flatMap(part => Object.values(part)),
);
/**
 * The distance between columns of nodes a conversion lays out, and its
 * guess at a row's height: the canvas then stacks them as measured.
 */
const COLUMN = 320;
const ROW = 300;

/**
 * Why a Generate image cannot become classic nodes, for a person; null
 * when it can.
 */
export function unconvertible(doc: WorkflowIn, id: string): string | null {
  const node = doc.nodes?.[id];
  if (node?.type !== 'model.generate_image') return 'Only Generate image.';
  const set = Object.entries(node.inputs ?? {}).filter(
    ([name, value]) =>
      !SAID.has(name) && value !== null && value !== undefined && value !== '',
  );
  if (set.length) {
    return 'Classic nodes do not take a starting picture or references yet.';
  }
  const seeded = wires(doc).some(
    wire => wire.from === id && wire.output === 'seed',
  );
  if (seeded) return 'Classic nodes do not give the seed they drew.';
  return null;
}

/** `<node>_<part>`, numbered when taken, in an id's 40 characters. */
function partId(doc: WorkflowIn, node: string, part: string): string {
  for (let count = 1; ; count++) {
    const suffix = count === 1 ? `_${part}` : `_${part}_${count}`;
    const id = node.slice(0, 40 - suffix.length) + suffix;
    if (!doc.nodes?.[id]) return id;
  }
}

/**
 * The simple nodes that take a picture as it is, by their ComfyUI twins,
 * which take it by the same name.
 */
const TWIN: Record<string, string | undefined> = {
  'lab.save_image': 'comfy.save_image',
  'lab.preview_image': 'comfy.preview_image',
};

/**
 * A Generate image as the classic nodes that draw the same picture for
 * the same seed: Load Checkpoint, two CLIP Text Encodes, Empty Latent
 * Image and KSampler, into a VAE Decode that keeps its id, so what took
 * its picture still does; a Save to gallery or Preview it fed becomes its
 * ComfyUI twin, so the graph reads as ComfyUI. What it feeds moves right
 * to make room.
 */
export function toClassic(
  doc: WorkflowIn,
  id: string,
  types: Map<string, NodeType>,
): WorkflowIn {
  const node = doc.nodes?.[id];
  if (!node || unconvertible(doc, id)) return doc;
  const given = node.inputs ?? {};
  const {x = 0, y = 0} = node.ui ?? {};
  let next = doc;
  const ids: Record<string, string> = {};
  const place = (
    part: string,
    type: string,
    column: number,
    row: number,
    inputs: Record<string, Value>,
  ) => {
    const made = part === 'decode' ? id : partId(next, id, part);
    ids[part] = made;
    const kept = Object.fromEntries(
      Object.entries(inputs).filter(
        ([, value]) => value !== undefined && value !== null && value !== '',
      ),
    );
    next = withNode(next, made, {
      type,
      version: types.get(type)?.version ?? 1,
      inputs: kept,
      ui: {x: x + column * COLUMN, y: y + row * ROW},
    });
  };
  const settings = (part: keyof typeof CLASSIC) =>
    Object.fromEntries(
      Object.entries(CLASSIC[part]).map(([to, from]) => [to, given[from]]),
    );
  const link = (part: string, output: string): Link => ({
    from: ids[part],
    output,
  });

  // Guidance is a Flux Guidance on each prompt, in a column of its own.
  const guided = given.guidance !== undefined && given.guidance !== null;
  const wide = guided ? 1 : 0;
  // Whatever took from the node, through any number of links, moves right.
  const after = Object.keys(doc.nodes ?? {}).filter(
    other => other !== id && takesFrom(doc, other, id),
  );
  next = move(
    next,
    after.map(other => {
      const ui = doc.nodes![other].ui;
      return [other, {x: (ui?.x ?? 0) + (3 + wide) * COLUMN, y: ui?.y ?? 0}];
    }),
  );
  place('checkpoint', 'sd.load_checkpoint', 0, 0, {});
  const clip = link('checkpoint', 'clip');
  place('positive', 'sd.encode_prompt', 1, 0, {
    clip,
    ...settings('positive'),
  });
  place('negative', 'sd.encode_prompt', 1, 1, {
    clip,
    ...settings('negative'),
  });
  place('latent', 'sd.empty_latent', 1, 2, settings('latent'));
  let positive = link('positive', 'conditioning');
  let negative = link('negative', 'conditioning');
  if (guided) {
    // On both, so they agree whatever the CFG scale.
    place('guidance', 'sd.flux_guidance', 2, 0, {
      conditioning: positive,
      ...settings('guide'),
    });
    place('negative_guidance', 'sd.flux_guidance', 2, 1, {
      conditioning: negative,
      ...settings('guide'),
    });
    positive = link('guidance', 'conditioning');
    negative = link('negative_guidance', 'conditioning');
  }
  place('sampler', 'sd.sampler', 2 + wide, 0, {
    model: link('checkpoint', 'model'),
    positive,
    negative,
    latent_image: link('latent', 'latent'),
    ...settings('sampler'),
  });
  place('decode', 'sd.vae_decode', 3 + wide, 0, {
    samples: link('sampler', 'latent'),
    vae: link('checkpoint', 'vae'),
  });
  for (const {to} of wires(doc).filter(wire => wire.from === id)) {
    const taker = next.nodes![to];
    const twin = TWIN[taker.type];
    if (twin) {
      next = withNode(next, to, {
        ...taker,
        type: twin,
        version: types.get(twin)?.version ?? 1,
      });
    }
  }
  return next;
}

/**
 * The range a number input takes: the painter's model's own for its
 * settings, which the model manager checks, never below the node type's;
 * the node type's for the rest.
 */
export function limits(
  input: InputSpec,
  painter: Painter | null,
): {minimum?: number; maximum?: number} {
  const least = input.field?.minimum ?? undefined;
  switch (input.feature) {
    case 'steps':
      return {minimum: least ?? 1, maximum: painter?.max_steps ?? undefined};
    case 'cfg_scale':
      // 1 is no guidance at all, the least the model manager takes.
      return {
        minimum: least ?? 1,
        maximum: painter?.max_cfg_scale ?? undefined,
      };
    case 'guidance':
      return {
        minimum: least ?? 0,
        maximum: painter?.max_guidance ?? undefined,
      };
    default:
      return {minimum: least, maximum: input.field?.maximum ?? undefined};
  }
}

/** What a Load LoRA's picker offers. */
export type LoraOffer =
  /** The painter's model takes none, and why, in words. */
  | {kind: 'unsupported'; why: string}
  | {
      kind: 'offered';
      loras: Lora[];
      chosen: Lora | null;
      /** A LoRA the node names that the library no longer has. */
      missing: string | null;
    };

/** What a Load LoRA set to `value` offers, from the painter's LoRAs. */
export function loraOffer(loras: Loras, value: unknown): LoraOffer {
  if (!loras.supported) {
    return {
      kind: 'unsupported',
      why: loras.why_not ?? 'Bloom applies no LoRAs to it.',
    };
  }
  const named = typeof value === 'string' && value !== '' ? value : null;
  const chosen = loras.loras.find(each => each.id === named) ?? null;
  return {
    kind: 'offered',
    loras: loras.loras,
    chosen,
    missing: named !== null && !chosen ? named : null,
  };
}
