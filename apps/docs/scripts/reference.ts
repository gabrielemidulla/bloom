// Writes the route tables of the two API reference pages from the exported
// OpenAPI schemas, so they cannot drift from the code.
//
//   pnpm reference          rewrites the tables
//   pnpm check:reference    fails if a page is out of date
//
// Only the text between the `reference:start` and `reference:end` comments of
// each page is generated. A core route's permission and tool risk come from
// its schema (`x-bloom-permission`, `x-bloom-tool`); routes open to everyone
// or to modules are listed here by operation id, and a listed id missing from
// the schema fails the run.
import {readFileSync, writeFileSync} from 'node:fs';
import path from 'node:path';

const root = path.join(import.meta.dirname, '../../..');
const content = path.join(import.meta.dirname, '../content/docs/reference');
const check = process.argv.includes('--check');

type Operation = {
  operationId: string;
  tags?: string[];
  summary?: string;
  description?: string;
  'x-bloom-permission'?: string;
  'x-bloom-tool'?: {risk: string};
  'x-bloom-session-only'?: boolean;
};
type Schema = {paths: Record<string, Record<string, Operation>>};

const PUBLIC = [
  'get_setup_status',
  'set_up',
  'log_in',
  'look_up_invitation',
  'accept_invitation',
  'pair_device',
];
const MODULE = [
  'get_own_settings',
  'update_own_settings',
  'publish_event',
  'announce_items_changed',
  'stay_busy',
  'get_own_model_plan',
  'list_own_slot_loras',
];
// A user, or a module with the `tools` permission acting for one.
const TOOL_GATEWAY = ['list_tools', 'call_tool', 'get_tool_call'];

function coreAccess(operation: Operation): string {
  const id = operation.operationId;
  const permission = operation['x-bloom-permission'];
  const tool = operation['x-bloom-tool'];
  let who = 'Signed in';
  if (PUBLIC.includes(id)) who = 'Public';
  else if (MODULE.includes(id)) who = 'Module token';
  else if (TOOL_GATEWAY.includes(id)) who = 'Signed in, or a module for its user';
  else if (permission) who = `\`${permission}\``;
  if (operation['x-bloom-session-only']) who += ', no access token';
  return tool ? `${who}; tool, ${tool.risk}` : who;
}

const ACCESS_NOTE: Record<string, string> = {
  set_up: 'Public, once',
  withdraw_tool_call: 'A module for its user, or an access token',
};

// Keeps text from being read as MDX: outside code spans, `{` and `<` are
// escaped, and a table cell cannot hold a pipe.
function mdx(text: string): string {
  return text
    .split(/(`[^`]*`)/)
    .map((part, index) =>
      index % 2
        ? part
        : part.replace(/\{/g, '\\{').replace(/</g, '&lt;').replace(/\|/g, '\\|'),
    )
    .join('');
}

function firstParagraph(operation: Operation): string {
  const text = operation.description ?? operation.summary ?? '';
  return text.split(/\n\s*\n/)[0].replace(/\s+/g, ' ').trim();
}

function title(tag: string): string {
  return tag.charAt(0).toUpperCase() + tag.slice(1);
}

function table(
  schema: Schema,
  prefix: string,
  access: (operation: Operation) => string,
  tagTitles: Record<string, string>,
): string {
  const groups = new Map<string, string[]>();
  for (const [route, methods] of Object.entries(schema.paths)) {
    for (const [method, operation] of Object.entries(methods)) {
      const tag = operation.tags?.[0] ?? 'other';
      const rows = groups.get(tag) ?? [];
      const who = ACCESS_NOTE[operation.operationId] ?? access(operation);
      rows.push(
        `| \`${method.toUpperCase()}\` | \`${prefix}${route}\` | ${who} | ${mdx(firstParagraph(operation))} |`,
      );
      groups.set(tag, rows);
    }
  }
  return [...groups]
    .map(
      ([tag, rows]) =>
        `### ${tagTitles[tag] ?? title(tag)}\n\n| Method | Path | Who | What it does |\n| --- | --- | --- | --- |\n${rows.join('\n')}`,
    )
    .join('\n\n');
}

const START = '{/* reference:start */}';
const END = '{/* reference:end */}';

function render(page: string, generated: string): string {
  const file = path.join(content, page);
  const text = readFileSync(file, 'utf8');
  const from = text.indexOf(START);
  const to = text.indexOf(END);
  if (from === -1 || to === -1 || to < from) {
    throw new Error(`${page} needs ${START} and ${END} comments.`);
  }
  const next = `${text.slice(0, from + START.length)}\n\n${generated}\n\n${text.slice(to)}`;
  if (next === text) return '';
  if (check) return page;
  writeFileSync(file, next);
  return page;
}

function load(file: string): Schema {
  return JSON.parse(readFileSync(path.join(root, file), 'utf8')) as Schema;
}

const core = load('apps/core/openapi.json');
const models = load('apps/models/openapi.json');

const knownCore = new Set(
  Object.values(core.paths).flatMap((methods) =>
    Object.values(methods).map((operation) => operation.operationId),
  ),
);
for (const id of [...PUBLIC, ...MODULE, ...TOOL_GATEWAY]) {
  if (!knownCore.has(id)) {
    throw new Error(`reference.ts lists ${id}, which is not in the core schema.`);
  }
}

const changed = [
  render(
    'core-api.mdx',
    table(core, '', coreAccess, {
      setup: 'First run',
      auth: 'Your account',
      users: 'Users',
      invitations: 'Invitations',
      devices: 'Devices',
      tokens: 'Access tokens',
      roles: 'Roles and permissions',
      modules: 'Modules',
      module: 'Calls a module makes',
      models: 'Models',
      tools: 'Tools, approvals and audit',
      connectors: 'Connectors',
      system: 'System',
    }),
  ),
  render(
    'model-manager-api.mdx',
    table(models, '', () => 'Bearer token', {
      catalog: 'Catalog and hardware',
      downloads: 'Downloads',
      roles: 'Roles',
      loaded: 'Loaded models',
      storage: 'Storage',
      library: 'Library',
      events: 'Events',
      inference: 'Inference',
    }),
  ),
].filter(Boolean);

if (check && changed.length > 0) {
  console.error(
    `Out of date: ${changed.join(', ')}. Run \`pnpm reference\` and commit the result.`,
  );
  process.exit(1);
}
console.log(changed.length ? `Updated ${changed.join(', ')}.` : 'Up to date.');
