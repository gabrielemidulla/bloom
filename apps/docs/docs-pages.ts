// The docs pages, read from content/docs at config time. routes.ts and the
// prerender list both use this, so adding an .mdx file is all it takes.
import {readdirSync} from 'node:fs';
import path from 'node:path';

export {markdownUrl} from './app/lib/urls.ts';

const root = path.join(import.meta.dirname, 'content/docs');

/** Page URLs: "/" for index.mdx, "/a/b" for a/b.mdx. */
export function pageUrls(): string[] {
  return readdirSync(root, {recursive: true, encoding: 'utf8'})
    .filter((file) => file.endsWith('.mdx'))
    .map((file) => {
      const parts = file.replace(/\.mdx$/, '').split(path.sep);
      if (parts.at(-1) === 'index') parts.pop();
      return `/${parts.join('/')}`;
    })
    .sort();
}
