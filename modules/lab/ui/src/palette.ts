/**
 * What the menu of node types shows for a query: the nodes of one set,
 * Simple or Advanced, grouped by category, and which one Enter adds.
 */

import type {NodeType} from './api/index.ts';

/** The two sets the menu keeps apart: ComfyUI's nodes are Advanced. */
export type NodeSet = 'simple' | 'advanced';

/**
 * The menu's order of categories: the Lab's own, then ComfyUI's menu
 * sections, in the order a graph runs through them, its utilities last.
 */
export const CATEGORIES: NodeType['category'][] = [
  'Models',
  'Text',
  'Numbers',
  'Pictures',
  'Masks',
  'Loaders',
  'Conditioning',
  'Sampling',
  'Latent',
  'Image',
  'Mask',
  'Utilities',
  'Custom Scripts',
  'Essentials',
  'KJNodes',
  'rgthree',
  'WAS Suite',
];

/** What the menu shows for a query in one set. */
export interface Found {
  /** The set's matching nodes under their categories; none is empty. */
  groups: {category: NodeType['category']; types: NodeType[]}[];
  /** The same nodes in the order they are listed. */
  rows: NodeType[];
  /** The row highlighted at first: the one Enter adds. */
  best: number;
  /** How many nodes of the other set match. */
  elsewhere: number;
}

export function setOf(type: NodeType): NodeSet {
  return type.advanced ? 'advanced' : 'simple';
}

function matches(type: NodeType, words: string[]): boolean {
  // ComfyUI's names find its nodes too: KSampler, CLIPTextEncode.
  const text =
    `${type.title} ${type.description} ${type.category} ${(type.aliases ?? []).join(' ')}`.toLowerCase();
  return words.every(word => text.includes(word));
}

export function find(types: NodeType[], query: string, set: NodeSet): Found {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const matching = types.filter(type => matches(type, words));
  const groups = CATEGORIES.map(category => ({
    category,
    types: matching.filter(
      type => setOf(type) === set && type.category === category,
    ),
  })).filter(group => group.types.length > 0);
  const rows = groups.flatMap(group => group.types);
  // The node named so, or else the first one listed.
  const named = query.trim().toLowerCase();
  const best = rows.findIndex(type =>
    type.title.toLowerCase().startsWith(named),
  );
  return {
    groups,
    rows,
    best: Math.max(best, 0),
    elsewhere: words.length
      ? matching.filter(type => setOf(type) !== set).length
      : 0,
  };
}
