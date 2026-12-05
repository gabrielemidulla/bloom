// Checks every internal link in the built site, so a dead one can't ship.
//
//   pnpm build && pnpm check:links
//
// Covers every built page, markdown twin and llms file: an internal link must
// be a built file, and its #anchor must be an id on that page.
// --dir <path> is the built site (default: build/client). Exits 1 when dead.
import {existsSync, readFileSync, readdirSync, statSync} from 'node:fs';
import path from 'node:path';

const args = process.argv.slice(2);
const at = args.indexOf('--dir');
const dir = path.resolve(
  at === -1 ? path.join(import.meta.dirname, '../build/client') : args[at + 1],
);

if (!existsSync(path.join(dir, 'index.html'))) {
  console.error(`No index.html in ${dir}. Run the docs build first.`);
  process.exit(2);
}

const isFile = (file: string) => existsSync(file) && statSync(file).isFile();

function served(url: string): string | undefined {
  const clean = url.split('?')[0].replace(/\/$/, '');
  return [clean, `${clean}/index.html`, `${clean}.html`]
    .map((item) => path.join(dir, item))
    .find(isFile);
}

const files = readdirSync(dir, {recursive: true, encoding: 'utf8'})
  .filter((file) => /\.(html|md)$/.test(file) || /^llms(-full)?\.txt$/.test(file))
  .map((file) => path.join(dir, file));
const text = new Map(files.map((file) => [file, readFileSync(file, 'utf8')]));
const ids = new Map(
  files
    .filter((file) => file.endsWith('.html'))
    .map((file) => [
      file,
      new Set([...text.get(file)!.matchAll(/\sid="([^"]+)"/g)].map((m) => m[1])),
    ]),
);

function links(file: string): string[] {
  const source = text.get(file)!;
  if (file.endsWith('.html')) {
    return [...source.matchAll(/<(?:a\b[^>]*?\shref|img\b[^>]*?\ssrc)="([^"]+)"/g)].map(
      (m) => m[1].replaceAll('&amp;', '&'),
    );
  }
  const prose = source.replace(/```[\s\S]*?```/g, '');
  return [...prose.matchAll(/\]\(([^)\s]+)\)/g)].map((m) => m[1]);
}

const dead: string[] = [];
let count = 0;
for (const file of files) {
  const from = `/${path.relative(dir, file)}`;
  for (const link of links(file)) {
    count += 1;
    if (/^(https?:|mailto:|data:)/.test(link)) continue;
    const [target, anchor] = link.split('#');
    if (!target) {
      if (anchor && ids.has(file) && !ids.get(file)!.has(anchor)) {
        dead.push(`${from}  ${link}  no such anchor`);
      }
      continue;
    }
    if (!target.startsWith('/')) {
      dead.push(`${from}  ${link}  a relative link`);
      continue;
    }
    const found = served(target);
    if (!found) {
      dead.push(`${from}  ${link}  404`);
      continue;
    }
    if (anchor && ids.has(found) && !ids.get(found)!.has(anchor)) {
      dead.push(`${from}  ${link}  no such anchor`);
    }
  }
}

console.log(`${files.length} files, ${count} links.`);
if (dead.length) {
  console.error(`${dead.join('\n')}\n${dead.length} dead.`);
  process.exit(1);
}
console.log('Every link resolves.');
