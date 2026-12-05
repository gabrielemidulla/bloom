// @ts-check
// Plain JavaScript: Node loads a Vite config's imports itself, and it will
// not strip types from files under node_modules, where a module's copy of
// @bloom/ui lives.
import {createHash} from 'node:crypto';
import {
  existsSync,
  readdirSync,
  readFileSync,
  statSync,
  writeFileSync,
} from 'node:fs';
import {join, relative, resolve, sep} from 'node:path';

import tailwindcss from '@tailwindcss/vite';

/** The major version of the bridge and tokens this kit builds against. */
const SDK = 1;
const SPEC = 'openapi.json';
const CLIENT = join('src', 'api');

/**
 * The files of a module's UI that decide its build, as `bloom-module check`
 * lists them: everything but dependencies, the build and dotfiles.
 * @param {string} root
 * @return {string[]} Paths relative to `root`, with `/`, sorted.
 */
function sources(root) {
  /** @type {string[]} */
  const files = [];
  /** @param {string} directory */
  const walk = directory => {
    for (const entry of readdirSync(directory, {withFileTypes: true})) {
      if (entry.name.startsWith('.')) continue;
      if (['node_modules', 'dist'].includes(entry.name)) continue;
      const path = join(directory, entry.name);
      if (entry.isDirectory()) walk(path);
      else if (entry.isFile())
        files.push(relative(root, path).split(sep).join('/'));
    }
  };
  walk(root);
  return files.sort();
}

/**
 * The hash `bloom-module check` compares with the one a build recorded, to
 * tell a committed `dist/` that no longer matches its source.
 * @param {string} root
 * @return {string}
 */
function sourceHash(root) {
  const hash = createHash('sha256');
  for (const file of sources(root)) {
    const content = readFileSync(join(root, file));
    hash.update(`${file}\0`).update(content).update('\0');
  }
  return hash.digest('hex');
}

/**
 * Regenerates the typed client in `src/api/` when `openapi.json` (written by
 * `bloom-module gen`) is newer than it.
 * @param {string} root
 */
async function generateApi(root) {
  const spec = join(root, SPEC);
  const marker = join(root, CLIENT, 'sdk.gen.ts');
  if (!existsSync(spec)) return;
  if (
    existsSync(marker) &&
    statSync(marker).mtimeMs >= statSync(spec).mtimeMs
  ) {
    return;
  }
  const {createClient} = await import('@hey-api/openapi-ts');
  await createClient({
    input: spec,
    output: join(root, CLIENT),
    logs: {level: 'silent'},
    plugins: [
      // Requests go through the bridge, which knows the module's base path.
      {name: '@hey-api/client-fetch', baseUrl: false, throwOnError: true},
      {name: '@hey-api/sdk', responseStyle: 'data', paramsStructure: 'flat'},
    ],
  });
}

/**
 * Vite plugins for a Bloom module's UI: Tailwind with Bloom's theme, relative
 * URLs (core serves the page under `/modules/{id}/ui/`), the host's current
 * tokens, the typed client and the build record `bloom-module check` reads.
 * @return {import('vite').PluginOption}
 */
export function bloom() {
  let root = '';
  let outDir = '';
  /** @type {import('vite').Plugin} */
  const plugin = {
    name: 'bloom',
    config: () => ({
      base: './',
      // One React in the page, even when @bloom/ui is a linked checkout.
      resolve: {dedupe: ['react', 'react-dom']},
      build: {
        outDir: 'dist',
        emptyOutDir: true,
        rollupOptions: {
          // Libraries mark React Server Components with "use client", which
          // means nothing in a page and would be reported for every icon.
          onwarn(warning, warn) {
            if (warning.code !== 'MODULE_LEVEL_DIRECTIVE') warn(warning);
          },
        },
      },
    }),
    configResolved(config) {
      root = config.root;
      outDir = config.build.outDir;
    },
    async buildStart() {
      if (existsSync(join(root, SPEC))) this.addWatchFile(join(root, SPEC));
      await generateApi(root);
    },
    transformIndexHtml: {
      order: 'post',
      // After the bundle's own copy of the tokens, so a page built against
      // older ones follows the values of the Bloom that serves it.
      handler: (_html, context) =>
        context.bundle
          ? [
              {
                tag: 'link',
                attrs: {rel: 'stylesheet', href: `/sdk/v${SDK}/tokens.css`},
                injectTo: 'head',
              },
            ]
          : undefined,
    },
    closeBundle() {
      writeFileSync(
        resolve(root, outDir, '.bloom-build.json'),
        `${JSON.stringify({sdk: SDK, source: sourceHash(root)}, null, 2)}\n`,
      );
    },
  };
  return [tailwindcss(), plugin];
}
