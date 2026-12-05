// The agent-facing surface: /llms.txt, /llms-full.txt and each page's .md.
import type {Node, Root} from 'fumadocs-core/page-tree';

import {source} from './source.ts';
import {markdownUrl} from './urls.ts';

/** Absolute origin for sitemap.xml; set VITE_SITE_URL when building for deploy. */
export const site: string = import.meta.env.VITE_SITE_URL ?? '';

const summary =
  'Bloom is a self-hosted platform for running personal AI on your own ' +
  'hardware. Each link is markdown; fetch only what you need.';

type Page = ReturnType<typeof source.getPages>[number];

/** One page as clean markdown: title, one-line summary, body. */
export async function pageMarkdown(page: Page): Promise<string> {
  const body = clean(await page.data.getText('processed'));
  const description = page.data.description ? `> ${page.data.description}\n\n` : '';
  return `# ${page.data.title}\n\n${description}${body}\n`;
}

/** The index: one line per page, grouped by the sidebar's sections. */
export function llmsIndex(): string {
  const lines = ['# Bloom Docs', '', `> ${summary}`, ''];
  for (const node of source.getPageTree().children) {
    if (node.type === 'separator') {
      if (lines.at(-1) !== '') lines.push('');
      lines.push(`## ${text(node.name)}`);
    } else if (node.type === 'page') {
      lines.push(item(node));
    }
  }
  lines.push('', '## Optional', `- [All pages in one file](${site}/llms-full.txt)`);
  return `${lines.join('\n')}\n`;
}

/** Every page, in sidebar order. */
export async function llmsFull(): Promise<string> {
  const pages = ordered(source.getPageTree());
  return (await Promise.all(pages.map(pageMarkdown))).join('\n');
}

export function pageForMarkdownPath(pathname: string): Page | undefined {
  const slugs = pathname.replace(/\.md$/, '').split('/').filter(Boolean);
  return source.getPage(slugs.length === 1 && slugs[0] === 'index' ? [] : slugs);
}

function item(node: Extract<Node, {type: 'page'}>): string {
  const description = byUrl(node.url)?.data.description;
  return `- [${text(node.name)}](${site}${markdownUrl(node.url)})${description ? `: ${description}` : ''}`;
}

function ordered(tree: Root): Page[] {
  return tree.children.flatMap((node) => {
    const page = node.type === 'page' ? byUrl(node.url) : undefined;
    return page ? [page] : [];
  });
}

function byUrl(url: string): Page | undefined {
  return source.getPages().find((page) => page.url === url);
}

function text(name: unknown): string {
  return typeof name === 'string' ? name : '';
}

/** Markdown for agents: site components as plain markdown, TODO comments and anchor spans dropped. */
function clean(markdown: string): string {
  let fenced = false;
  const out: string[] = [];
  for (const raw of markdown.split('\n')) {
    if (/^\s*(```|~~~)/.test(raw)) fenced = !fenced;
    const line = fenced ? raw : prose(raw);
    if (line === null) continue;
    if (!fenced && line.trim() === '' && out.at(-1)?.trim() === '') continue;
    out.push(line);
  }
  return out.join('\n').trim();
}

function prose(line: string): string | null {
  if (/^\{\/\*.*\*\/\}$/.test(line.trim())) return null;
  const callout = line.match(/^<Callout(?: type="[^"]*")?(?: title="([^"]*)")?>$/);
  if (callout) return callout[1] ? `**${callout[1]}.**` : '';
  if (/^<\/Callout>$/.test(line.trim())) return '';
  return line
    .replace(/<span id="[^"]*" \/>/g, '')
    .replace(/^(#{1,6} .*?)\s*\[#[^\]]+\]\s*$/, '$1');
}
