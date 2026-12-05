// Writes the route tables of the two API reference pages from the exported
// OpenAPI schemas, so they cannot drift from the code.
//
//   pnpm reference          rewrites the tables
//   pnpm check:reference    fails if a page is out of date
//
// Only the text between the `reference:start` and `reference:end` comments of
// each page is generated. Who may call a core route is not in its schema, so
// it is listed here by operation id; a route missing from the schema, or one
// that is neither listed nor signed-in-only, is a mistake and fails the run.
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
const ADMIN = [
  'list_users',
  'update_user',
  'delete_user',
  'list_invitations',
  'create_invitation',
  'delete_invitation',
  'install_module',
  'uninstall_module',
  'enable_module',
  'disable_module',
  'get_module_plan',
  'get_module_settings',
  'update_module_settings',
  'get_module_logs',
];
const MODULE = ['get_own_settings', 'update_own_settings', 'publish_event'];
// Everything else under /models is for any signed-in user, except these.
const MODELS_READS_BY_POST = ['models_plan_slots'];

function coreAccess(method: string, id: string): string {
  if (PUBLIC.includes(id)) return 'Public';
  if (ADMIN.includes(id)) return 'Admin';
  if (MODULE.includes(id)) return 'Module token';
  if (id.startsWith('models_')) {
    const reads = method === 'get' || MODELS_READS_BY_POST.includes(id);
    return reads ? 'Signed in' : 'Admin';
  }
  return 'Signed in';
}

const ACCESS_NOTE: Record<string, string> = {
  set_up: 'Public, once',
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
  access: (method: string, id: string) => string,
  tagTitles: Record<string, string>,
): string {
  const groups = new Map<string, string[]>();
  for (const [route, methods] of Object.entries(schema.paths)) {
    for (const [method, operation] of Object.entries(methods)) {
      const tag = operation.tags?.[0] ?? 'other';
      const rows = groups.get(tag) ?? [];
      const who = ACCESS_NOTE[operation.operationId] ?? access(method, operation.operationId);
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
for (const id of [...PUBLIC, ...ADMIN, ...MODULE]) {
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
      modules: 'Modules',
      module: 'Calls a module makes',
      models: 'Models',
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
