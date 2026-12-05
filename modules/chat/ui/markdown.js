/**
 * @fileoverview A small, safe Markdown renderer for chat replies.
 *
 * It builds DOM nodes and sets only text, never HTML, so a reply cannot
 * inject markup or script. It covers what models write: paragraphs,
 * headings, lists, quotes, tables, rules, fenced code, and inline code,
 * emphasis, strikethrough and links. Unfinished Markdown, as in a reply
 * still being written, renders as far as it goes.
 */

import {icon} from './icons.js';

const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([\w+#.-]*)/;
const HEADING = /^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const RULE = /^ {0,3}([-*_])(\s*\1){2,}\s*$/;
const QUOTE = /^ {0,3}> ?/;
const ITEM = /^( *)([-*+]|\d{1,9}[.)])\s+/;
const TABLE_DIVIDER = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
const SAFE_URL = /^(https?:|mailto:)/i;

/** Inline syntax, earliest match first; each has one handler below. */
const INLINE = new RegExp(
  [
    /\\([\\`*_{}[\]()#+\-.!~|>])/, // 1: escape
    /(`+)([^`]|[^`][\s\S]*?[^`])\2(?!`)/, // 2, 3: code
    /\[([^\]]+)\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)/, // 4, 5: link
    /<(https?:\/\/[^\s>]+)>/, // 6: autolink
    /(https?:\/\/[^\s<>()]*[^\s<>().,;:!?'"*_~])/, // 7: bare URL
    /(\*\*|__)(?=\S)([\s\S]*?\S)\8/, // 8, 9: strong
    /~~(?=\S)([\s\S]*?\S)~~/, // 10: strikethrough
    /\*(?=[^\s*])([\s\S]*?[^\s*])\*|\b_(?=\S)([\s\S]*?\S)_\b/, // 11, 12: em
  ]
    .map(pattern => pattern.source)
    .join('|'),
);

/**
 * Creates an element with optional text.
 * @param {string} tag
 * @param {string=} text
 * @return {!HTMLElement}
 */
function el(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

/**
 * Appends a link, or just its text when the URL is not a web or mail link.
 * @param {!Node} parent
 * @param {string} url
 * @param {string} label
 */
function appendLink(parent, url, label) {
  if (!SAFE_URL.test(url)) {
    parent.append(label);
    return;
  }
  const link = el('a');
  link.href = url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  renderInline(label, link);
  parent.append(link);
}

/**
 * Renders inline Markdown into a parent node.
 * @param {string} text
 * @param {!Node} parent
 */
function renderInline(text, parent) {
  let rest = text;
  while (rest) {
    const match = INLINE.exec(rest);
    if (!match) {
      parent.append(rest);
      return;
    }
    if (match.index) parent.append(rest.slice(0, match.index));
    rest = rest.slice(match.index + match[0].length);
    const m = match;
    if (m[1] !== undefined) {
      parent.append(m[1]);
    } else if (m[3] !== undefined) {
      parent.append(el('code', m[3].replace(/^ (.+) $/, '$1')));
    } else if (m[4] !== undefined) {
      appendLink(parent, m[5], m[4]);
    } else if (m[6] !== undefined || m[7] !== undefined) {
      appendLink(parent, m[6] ?? m[7], m[6] ?? m[7]);
    } else {
      const [tag, inner] =
        m[9] !== undefined
          ? ['strong', m[9]]
          : m[10] !== undefined
            ? ['del', m[10]]
            : ['em', m[11] ?? m[12]];
      const node = el(tag);
      renderInline(inner, node);
      parent.append(node);
    }
  }
}

/**
 * Splits a table row into its cells.
 * @param {string} line
 * @return {!Array<string>}
 */
function cells(line) {
  return line
    .trim()
    .replace(/^\||\|$/g, '')
    .split(/(?<!\\)\|/)
    .map(cell => cell.trim());
}

/**
 * Builds a code block: a label, a copy button and the code.
 * @param {string} code
 * @param {string} language
 * @return {!HTMLElement}
 */
function codeBlock(code, language) {
  const block = el('div');
  block.className = 'code-block';
  const bar = el('div');
  bar.className = 'code-bar';
  bar.append(el('span', language || 'code'));
  const copy = el('button');
  copy.type = 'button';
  copy.className = 'ghost icon-button copy-code';
  copy.dataset.copy = code;
  copy.setAttribute('aria-label', 'Copy code');
  copy.title = 'Copy code';
  copy.append(icon('copy'));
  bar.append(copy);
  const pre = el('pre');
  pre.append(el('code', code));
  block.append(bar, pre);
  return block;
}

/**
 * Renders the blocks of Markdown lines into a parent node.
 * @param {!Array<string>} lines
 * @param {!Node} parent
 * @param {boolean=} tight Whether a lone paragraph needs no `<p>`, as in
 *     the items of a tight list.
 */
function renderBlocks(lines, parent, tight = false) {
  let i = 0;
  const blank = line => !line.trim();
  const startsBlock = line =>
    FENCE.test(line) ||
    HEADING.test(line) ||
    RULE.test(line) ||
    QUOTE.test(line) ||
    ITEM.test(line);
  const nodes = [];
  while (i < lines.length) {
    const line = lines[i];
    let match;
    if (blank(line)) {
      i++;
    } else if ((match = FENCE.exec(line))) {
      const fence = match[1];
      const indent = line.match(/^ */)[0].length;
      const code = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith(fence)) {
        const own = /^ */.exec(lines[i])[0].length;
        code.push(lines[i].slice(Math.min(indent, own)));
        i++;
      }
      i++;
      nodes.push(codeBlock(code.join('\n'), match[2]));
    } else if ((match = HEADING.exec(line))) {
      const heading = el(`h${Math.min(match[1].length + 2, 6)}`);
      renderInline(match[2], heading);
      nodes.push(heading);
      i++;
    } else if (RULE.test(line) && !ITEM.test(line)) {
      nodes.push(el('hr'));
      i++;
    } else if (QUOTE.test(line)) {
      const quoted = [];
      while (i < lines.length && QUOTE.test(lines[i])) {
        quoted.push(lines[i].replace(QUOTE, ''));
        i++;
      }
      const quote = el('blockquote');
      renderBlocks(quoted, quote);
      nodes.push(quote);
    } else if ((match = ITEM.exec(line))) {
      const ordered = /\d/.test(match[2]);
      const indent = match[1].length;
      const list = el(ordered ? 'ol' : 'ul');
      if (ordered && parseInt(match[2], 10) !== 1) {
        list.start = parseInt(match[2], 10);
      }
      let loose = false;
      while (i < lines.length) {
        const item = ITEM.exec(lines[i]);
        const sameList =
          item && item[1].length === indent && /\d/.test(item[2]) === ordered;
        if (!sameList) break;
        const content = [lines[i].slice(item[0].length)];
        const contentIndent = item[0].length;
        i++;
        while (i < lines.length) {
          const next = lines[i];
          const nextIndent = /^ */.exec(next)[0].length;
          if (blank(next)) {
            const following = lines[i + 1];
            if (
              following === undefined ||
              /^ */.exec(following)[0].length <= indent
            ) {
              if (following !== undefined && ITEM.test(following)) {
                loose = true;
              }
              break;
            }
            content.push('');
          } else if (nextIndent > indent) {
            content.push(next.slice(Math.min(nextIndent, contentIndent)));
          } else if (!startsBlock(next) && !blank(content.at(-1))) {
            content.push(next.trim()); // A lazy continuation.
          } else {
            break;
          }
          i++;
        }
        while (i < lines.length && blank(lines[i])) {
          if (!ITEM.test(lines[i + 1] ?? '')) break;
          i++;
        }
        const li = el('li');
        renderBlocks(content, li, !loose);
        list.append(li);
      }
      nodes.push(list);
    } else if (
      line.includes('|') &&
      i + 1 < lines.length &&
      TABLE_DIVIDER.test(lines[i + 1]) &&
      lines[i + 1].includes('-')
    ) {
      const table = el('table');
      const head = el('thead');
      const row = el('tr');
      for (const cell of cells(line)) {
        const th = el('th');
        renderInline(cell, th);
        row.append(th);
      }
      head.append(row);
      const body = el('tbody');
      i += 2;
      while (i < lines.length && lines[i].includes('|') && !blank(lines[i])) {
        const tr = el('tr');
        for (const cell of cells(lines[i])) {
          const td = el('td');
          renderInline(cell, td);
          tr.append(td);
        }
        body.append(tr);
        i++;
      }
      table.append(head, body);
      const scroll = el('div');
      scroll.className = 'table-scroll';
      scroll.append(table);
      nodes.push(scroll);
    } else {
      const paragraph = [];
      while (i < lines.length && !blank(lines[i])) {
        if (paragraph.length && startsBlock(lines[i])) break;
        paragraph.push(lines[i].trim());
        i++;
      }
      const p = el('p');
      renderInline(paragraph.join('\n'), p);
      nodes.push(p);
    }
  }
  if (tight && nodes.length && nodes[0].tagName === 'P') {
    parent.append(...nodes[0].childNodes, ...nodes.slice(1));
  } else {
    parent.append(...nodes);
  }
}

/**
 * Replaces a node's content with rendered Markdown.
 * @param {string} markdown
 * @param {!Element} target
 */
export function renderMarkdown(markdown, target) {
  const fragment = document.createDocumentFragment();
  renderBlocks(markdown.replace(/\r\n?/g, '\n').split('\n'), fragment);
  target.replaceChildren(fragment);
}
