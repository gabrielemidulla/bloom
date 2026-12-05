/**
 * What the assistant may do for you, as rows and presets. Core keeps one
 * grant per permission (`deny`, `ask`, `allow`); a permission without one
 * follows the defaults: tools that read run, others ask. Destructive tools
 * always ask, whatever the grant.
 */

export type Mode = 'deny' | 'ask' | 'allow';
export type Risk = 'read' | 'write' | 'destructive';
export type Preset = 'read-only' | 'ask-first' | 'trusted';

/** Grants by permission, only where they differ from the default. */
export type Grants = Record<string, Mode>;

/** The permissions tools need: core's, modules' and connectors'. */
export const TOOL_PERMISSIONS = [
  'modules:read',
  'modules:use',
  'modules:manage',
  'models:read',
  'models:manage',
  'connectors:use',
  'users:manage',
  'settings:read',
];

export interface GrantRow {
  permission: string;
  /** Whether the person's role has it; the assistant never has more. */
  held: boolean;
  /** The risks of its tools, as listed for the person. */
  risks: Risk[];
}

/** The riskiest thing a row's tools do; `read` for a row of unknown tools. */
export function topRisk(row: GrantRow): Risk {
  if (row.risks.includes('destructive')) return 'destructive';
  if (row.risks.includes('write')) return 'write';
  if (row.risks.length) return 'read';
  return row.permission.endsWith(':read') ? 'read' : 'write';
}

/** What a row does without a grant, as one of the three choices. */
export function defaultMode(row: GrantRow): Mode {
  return topRisk(row) === 'read' ? 'allow' : 'ask';
}

/** Whether every tool of the row deletes, so it can never run unasked. */
export function onlyDestructive(row: GrantRow): boolean {
  return (
    row.risks.length > 0 && row.risks.every(risk => risk === 'destructive')
  );
}

/** Whether the person can choose anything for the row. */
export function editable(row: GrantRow, agent: boolean): boolean {
  return agent && row.held;
}

/** The choice a row shows: refused if the role lacks it, else the grant. */
export function modeOf(row: GrantRow, grants: Grants, agent: boolean): Mode {
  if (!editable(row, agent)) return 'deny';
  return grants[row.permission] ?? defaultMode(row);
}

/** Sets a row's choice; choosing the default removes the grant. */
export function choose(grants: Grants, row: GrantRow, mode: Mode): Grants {
  const next = {...grants};
  if (mode === defaultMode(row)) delete next[row.permission];
  else next[row.permission] = mode;
  return next;
}

/** The grants a preset gives the rows the person may change. */
export function presetGrants(
  preset: Preset,
  rows: GrantRow[],
  agent: boolean,
): Grants {
  let grants: Grants = {};
  for (const row of rows.filter(row => editable(row, agent))) {
    const mode: Mode =
      preset === 'ask-first'
        ? defaultMode(row)
        : preset === 'trusted'
          ? onlyDestructive(row)
            ? 'ask'
            : 'allow'
          : topRisk(row) === 'read'
            ? 'allow'
            : 'deny';
    grants = choose(grants, row, mode);
  }
  return grants;
}

/** The preset the grants amount to, or `custom`. */
export function presetOf(
  grants: Grants,
  rows: GrantRow[],
  agent: boolean,
): Preset | 'custom' {
  const shown = rows.filter(row => editable(row, agent));
  const same = (other: Grants) =>
    shown.every(
      row => modeOf(row, grants, agent) === modeOf(row, other, agent),
    );
  for (const preset of ['ask-first', 'read-only', 'trusted'] as const) {
    if (same(presetGrants(preset, rows, agent))) return preset;
  }
  return 'custom';
}

/** Core's grants, without the ones that say the same as the default. */
export function fromBody(
  body: Array<{permission: string; mode: Mode}>,
  rows: GrantRow[],
): Grants {
  let grants: Grants = {};
  for (const {permission, mode} of body) {
    const row = rows.find(row => row.permission === permission);
    if (row) grants = choose(grants, row, mode);
  }
  return grants;
}

/** The grants as core takes them, for the rows the person may change. */
export function toBody(
  grants: Grants,
  rows: GrantRow[],
  agent: boolean,
): Array<{permission: string; mode: Mode}> {
  return rows
    .filter(row => editable(row, agent) && grants[row.permission])
    .map(row => ({permission: row.permission, mode: grants[row.permission]}));
}

/** The rows for a person: the permissions tools need, with their risks. */
export function rowsFor(
  held: string[],
  tools: Array<{permission: string; risk: Risk}>,
): GrantRow[] {
  return TOOL_PERMISSIONS.map(permission => ({
    permission,
    held: held.includes(permission),
    risks: [
      ...new Set(
        tools.filter(tool => tool.permission === permission).map(t => t.risk),
      ),
    ],
  }));
}
