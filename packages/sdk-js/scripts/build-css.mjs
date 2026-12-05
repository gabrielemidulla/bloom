// Builds dist/bloom.css: the Geist font faces, the design tokens the dashboard
// itself consumes (src/tokens.css) and the base component styles. The fonts
// are copied next to it so a module's UI works offline.
import {cpSync, mkdirSync, readFileSync, writeFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {dirname, join} from 'node:path';

const require = createRequire(import.meta.url);
const root = join(import.meta.dirname, '..');
const fonts = join(root, 'dist/fonts');
mkdirSync(fonts, {recursive: true});

const fontFaces = ['geist', 'geist-mono'].map(name => {
  const css = require.resolve(`@fontsource-variable/${name}/index.css`);
  cpSync(join(dirname(css), 'files'), fonts, {
    recursive: true,
    filter: file => !file.includes('-italic'),
  });
  return readFileSync(css, 'utf8').replaceAll('./files/', './fonts/');
});

const read = file => readFileSync(join(root, 'src', file), 'utf8');
writeFileSync(
  join(root, 'dist/bloom.css'),
  [...fontFaces, read('tokens.css'), read('base.css')].join('\n'),
);
