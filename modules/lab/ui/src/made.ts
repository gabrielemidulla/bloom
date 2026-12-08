/**
 * What a node shows under itself of a run besides pictures: the text and
 * numbers it made, one line each, or what a Display Any is given; and where
 * the Image Comparer's slider is.
 */

import type {Link, Node, NodeType} from './api/index.ts';
import {isLink} from './graph.ts';
import type {Outputs} from './run.ts';

export type Output = Outputs[string];

/** A text or number a node shows. */
export interface Shown {
  /** Its output's name, or a Display Any's input's. */
  name: string;
  label: string;
  kind: 'text' | 'number';
  /** As it is shown: a number as the Lab writes it. */
  text: string;
  /** A text's whole length, when the run sent only its start. */
  length?: number;
}

/** Nodes whose seed shows in a line of its own, with Keep or "This run". */
const SEEDED = new Set(['lab.seed', 'model.generate_image', 'sd.sampler']);

/** Nodes that show what an input of theirs is given, by that input. */
const DISPLAYS: Record<string, string | undefined> = {
  'comfy.rgthree.display_any': 'source',
};

/** A number as the Lab writes it: whole, or to twelve figures. */
export function numberText(value: number): string {
  return Number.isInteger(value)
    ? String(value)
    : String(Number(value.toPrecision(12)));
}

function asShown(name: string, label: string, output: Output): Shown[] {
  if (output.type === 'number') {
    return [{name, label, kind: 'number', text: numberText(output.value)}];
  }
  if (output.type === 'text') {
    const length = output.length ?? undefined;
    return [{name, label, kind: 'text', text: output.value, length}];
  }
  return [];
}

/**
 * Whether an output is only the value set on its node, which the node's
 * field already shows: a Text's text, a Number's or an Int's value.
 */
function echoes(type: NodeType, data: Node, output: Output): boolean {
  const [input, ...more] = type.inputs ?? [];
  if (!input || more.length || (type.outputs ?? []).length !== 1) {
    return false;
  }
  const set = data.inputs?.[input.name] ?? input.field?.default;
  if (set === null || set === undefined || isLink(set)) return false;
  if (output.type === 'number') return set === output.value;
  return output.type === 'text' && set === output.value;
}

/**
 * The text and numbers a node shows after a run, in its outputs' order:
 * neither pictures, nor a seed it shows otherwise, nor a value its field
 * already shows. A Display Any shows what it is given (`given` reads it
 * from the run, through any Reroutes).
 */
export function shownValues(
  type: NodeType,
  data: Node,
  outputs: Outputs | null | undefined,
  given: (link: Link) => Output | undefined,
): Shown[] {
  const display = DISPLAYS[type.type];
  if (display) {
    const link = data.inputs?.[display];
    const output = isLink(link) ? given(link) : undefined;
    const label =
      type.inputs?.find(each => each.name === display)?.label ?? display;
    return output ? asShown(display, label, output) : [];
  }
  return (type.outputs ?? []).flatMap(spec => {
    const output = outputs?.[spec.name];
    if (!output) return [];
    if (spec.name === 'seed' && SEEDED.has(type.type)) return [];
    if (echoes(type, data, output)) return [];
    return asShown(spec.name, spec.label, output);
  });
}

/**
 * Where a pointer is across a frame, in percent from its left, held to the
 * frame: the Image Comparer's slider follows it.
 */
export function across(x: number, left: number, width: number): number {
  if (width <= 0) return 50;
  return Math.min(100, Math.max(0, ((x - left) / width) * 100));
}
