import {createContext, useContext} from 'react';

import type {Loras, NodeType, Painter, Problem, WorkflowIn} from './api';
import type {RunView} from './run';

/** A change to the workflow; `key` merges quick changes into one undo. */
export type Change = (
  update: (doc: WorkflowIn) => WorkflowIn,
  key?: string,
) => void;

/**
 * What every node on the canvas reads: the workflow, what each type is,
 * the run, and what can be done. Nodes read it here rather than through
 * the canvas's node data, so typing in one does not rebuild the others.
 */
export interface Lab {
  doc: WorkflowIn;
  types: Map<string, NodeType>;
  painter: Painter | null;
  /**
   * The library's LoRAs the painter takes: undefined until listed, null
   * when they could not be.
   */
  loras: Loras | null | undefined;
  run: RunView | null;
  /** What stops the workflow from running, by node. */
  problems: Record<string, Problem[]>;
  change: Change;
  /** A change of how the canvas looks: saved, and no step of undo. */
  keep: (update: (doc: WorkflowIn) => WorkflowIn) => void;
  runTo: (node: string) => void;
  duplicate: (node: string) => void;
  remove: (node: string) => void;
  /** Turns a Generate image into classic nodes, laid out as measured. */
  convert: (node: string) => void;
  upload: (node: string, input: string, file: File) => void;
  /** Opens a picture large. */
  view: (picture: string) => void;
}

export const LabContext = createContext<Lab | null>(null);

export function useLab(): Lab {
  const lab = useContext(LabContext);
  if (!lab) throw new Error('useLab is used outside the canvas.');
  return lab;
}
