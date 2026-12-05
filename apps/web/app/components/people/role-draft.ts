/**
 * A role being edited: what changed since it was saved, and the update
 * that saves it.
 */

export type ModuleAccess = '*' | string[];

export interface RoleDraft {
  name: string;
  permissions: string[];
  modules: ModuleAccess;
}

export interface RoleChanges {
  /** How many things changed, as the save bar counts them. */
  count: number;
  /** Only the fields that changed. */
  update: Partial<RoleDraft>;
}

function symmetricDifference(a: string[], b: string[]): number {
  return (
    a.filter(item => !b.includes(item)).length +
    b.filter(item => !a.includes(item)).length
  );
}

function modulesChanged(a: ModuleAccess, b: ModuleAccess): number {
  if (a === '*' || b === '*') return a === b ? 0 : 1;
  return symmetricDifference(a, b);
}

/** What changed from `saved` to `draft`. */
export function changesOf(saved: RoleDraft, draft: RoleDraft): RoleChanges {
  const update: Partial<RoleDraft> = {};
  let count = 0;
  const name = draft.name.trim();
  if (name !== saved.name) {
    update.name = name;
    count++;
  }
  const permissions = symmetricDifference(saved.permissions, draft.permissions);
  if (permissions) {
    update.permissions = [...draft.permissions].sort();
    count += permissions;
  }
  const modules = modulesChanged(saved.modules, draft.modules);
  if (modules) {
    update.modules = draft.modules === '*' ? '*' : [...draft.modules].sort();
    count += modules;
  }
  return {count, update};
}

/** Turns a permission on or off. */
export function togglePermission(
  draft: RoleDraft,
  permission: string,
  on: boolean,
): RoleDraft {
  const others = draft.permissions.filter(name => name !== permission);
  return {...draft, permissions: on ? [...others, permission] : others};
}

/** Lets the role open a module, or not; `*` stays `*` only for `on`. */
export function toggleModule(
  draft: RoleDraft,
  module: string,
  on: boolean,
  every: string[],
): RoleDraft {
  const current = draft.modules === '*' ? every : draft.modules;
  const others = current.filter(id => id !== module);
  return {...draft, modules: on ? [...others, module] : others};
}

/** A name for a copy that no role has yet: `Family copy`, `Family copy 2`. */
export function copyName(name: string, taken: string[]): string {
  const lower = taken.map(other => other.toLowerCase());
  let candidate = `${name} copy`;
  for (let n = 2; lower.includes(candidate.toLowerCase()); n++) {
    candidate = `${name} copy ${n}`;
  }
  return candidate;
}
