// Builds dist/, which core serves at /sdk/v1/: the bridge (bloom.js), the
// tokens built module UIs load over their own copy (tokens.css) and, frozen
// for pages written without a build, bloom.css with its fonts. Packages that
// depend on @bloom/ui compile its source instead and never need this.
import {cpSync, mkdirSync, readFileSync, writeFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {dirname, join} from 'node:path';

import {build} from 'vite';

const require = createRequire(import.meta.url);
const root = join(import.meta.dirname, '..');
const dist = join(root, 'dist');

await build({
  configFile: false,
  logLevel: 'warn',
  build: {
    lib: {
      entry: join(root, 'src/bridge/bloom.ts'),
      formats: ['es'],
      fileName: () => 'bloom.js',
    },
    outDir: dist,
    emptyOutDir: true,
    target: 'es2022',
  },
});

const fonts = join(dist, 'fonts');
mkdirSync(fonts, {recursive: true});
const fontFaces = ['inter', 'geist-mono'].map(name => {
  const css = require.resolve(`@fontsource-variable/${name}/index.css`);
  cpSync(join(dirname(css), 'files'), fonts, {
    recursive: true,
    // Only what index.css names: the upright variable faces.
    filter: file => !file.endsWith('.woff2') || file.endsWith('-wght-normal.woff2'),
  });
  return readFileSync(css, 'utf8').replaceAll('./files/', './fonts/');
});

const read = file => readFileSync(join(root, 'src', file), 'utf8');
writeFileSync(join(dist, 'tokens.css'), read('tokens.css'));
writeFileSync(
  join(dist, 'bloom.css'),
  [...fontFaces, read('tokens.css'), read('sdk/base.css')].join('\n'),
);
