/**
 * A small, safe Markdown renderer for model replies. It builds React
 * elements and never HTML, so a reply cannot inject markup or script. It
 * covers what models write: paragraphs, headings, lists, quotes, tables,
 * rules, fenced code, and inline code, emphasis, strikethrough and links.
 * Unfinished Markdown, as in a reply still being written, renders as far as
 * it goes.
 */

import {CheckIcon, CopyIcon, WrapTextIcon} from 'lucide-react';
import {Fragment, useState} from 'react';

import {cn} from '../cn';
import {Button} from '../components/button';

const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([\w+#.-]*)/;
const HEADING = /^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const RULE = /^ {0,3}([-*_])(\s*\1){2,}\s*$/;
const QUOTE = /^ {0,3}> ?/;
const ITEM = /^( *)([-*+]|\d{1,9}[.)])\s+/;
const TABLE_DIVIDER = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
const SAFE_URL = /^(https?:|mailto:)/i;

/** Inline syntax, earliest match first; each has one branch below. */
const INLINE = new RegExp(
  [
    /\\([\\`*_{}[\]()#+\-.!~|>])/, // 1: escape
    /(`+)([^`]|[^`][\s\S]*?[^`])\2(?!`)/, // 2, 3: code
    /\[([^\]]+)\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)/, // 4, 5: link
    /<(https?:\/\/[^\s>]+)>/, // 6: autolink
    /(https?:\/\/[^\s<>()]*[^\s<>().,;:!?'"*_~])/, // 7: bare URL
    // A string: alone, this pattern's \8 would name no group.
    String.raw`(\*\*|__)(?=\S)([\s\S]*?\S)\8`, // 8, 9: strong
    /~~(?=\S)([\s\S]*?\S)~~/, // 10: strikethrough
    /\*(?=[^\s*])([\s\S]*?[^\s*])\*|\b_(?=\S)([\s\S]*?\S)_\b/, // 11, 12: em
  ]
    .map(pattern => (typeof pattern === 'string' ? pattern : pattern.source))
    .join('|'),
);

/** Copies text, falling back on the older way where the API is refused. */
async function copyText(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const area = document.createElement('textarea');
    area.value = text;
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.append(area);
    area.select();
    const copied = document.execCommand('copy');
    area.remove();
    if (!copied) throw new Error('Copying is not allowed here.');
  }
}

/** A button that copies `text` and says so for a moment. */
function CopyButton({
  text,
  label = 'Copy',
  onError,
  className,
}: {
  text: string;
  label?: string;
  /** Called when the page may not copy, to say so. */
  onError?: () => void;
  className?: string;
}) {
  const [copied, setCopied] = useState(false);
  return (
    <Button
      variant="ghost"
      size="icon-sm"
      aria-label={copied ? 'Copied' : label}
      title={copied ? 'Copied' : label}
      className={cn('text-muted-foreground hover:text-foreground', className)}
      onClick={() =>
        copyText(text).then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        }, onError)
      }
    >
      {copied ? <CheckIcon /> : <CopyIcon />}
    </Button>
  );
}

function Link({url, children}: {url: string; children: React.ReactNode}) {
  if (!SAFE_URL.test(url)) return children;
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      className="underline underline-offset-[0.2em]"
    >
      {children}
    </a>
  );
}

function inline(text: string): React.ReactNode[] {
  const nodes: React.ReactNode[] = [];
  let rest = text;
  while (rest) {
    const m = INLINE.exec(rest);
    if (!m) {
      nodes.push(rest);
      break;
    }
    if (m.index) nodes.push(rest.slice(0, m.index));
    rest = rest.slice(m.index + m[0].length);
    const key = nodes.length;
    if (m[1] !== undefined) {
      nodes.push(m[1]);
    } else if (m[3] !== undefined) {
      nodes.push(
        <code
          key={key}
          className="rounded-sm bg-muted px-1.25 py-0.5 font-mono text-[0.8125rem]"
        >
          {m[3].replace(/^ (.+) $/, '$1')}
        </code>,
      );
    } else if (m[4] !== undefined) {
      nodes.push(
        <Link key={key} url={m[5]}>
          {inline(m[4])}
        </Link>,
      );
    } else if (m[6] !== undefined || m[7] !== undefined) {
      const url = m[6] ?? m[7];
      nodes.push(
        <Link key={key} url={url}>
          {url}
        </Link>,
      );
    } else if (m[9] !== undefined) {
      nodes.push(
        <strong key={key} className="font-semibold">
          {inline(m[9])}
        </strong>,
      );
    } else if (m[10] !== undefined) {
      nodes.push(<del key={key}>{inline(m[10])}</del>);
    } else {
      nodes.push(<em key={key}>{inline(m[11] ?? m[12])}</em>);
    }
  }
  return nodes;
}

function cells(line: string): string[] {
  return line
    .trim()
    .replace(/^\||\|$/g, '')
    .split(/(?<!\\)\|/)
    .map(cell => cell.trim());
}

const indentOf = (line: string) => /^ */.exec(line)![0].length;
const blank = (line: string | undefined) => !line?.trim();
const startsBlock = (line: string) =>
  FENCE.test(line) ||
  HEADING.test(line) ||
  RULE.test(line) ||
  QUOTE.test(line) ||
  ITEM.test(line);

const HEADINGS = ['h3', 'h4', 'h5', 'h6', 'h6', 'h6'] as const;
const HEADING_SIZES = [
  'text-[1.25rem]',
  'text-[1.0625rem]',
  'text-[0.9375rem]',
];

/**
 * Renders Markdown lines as blocks. In a tight list item a lone paragraph
 * needs no `<p>`.
 */
function blocks(lines: string[], tight = false): React.ReactNode[] {
  const nodes: React.ReactNode[] = [];
  let lonePara: React.ReactNode[] | null = null;
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const key = nodes.length;
    let match: RegExpExecArray | null;
    if (blank(line)) {
      i++;
    } else if ((match = FENCE.exec(line))) {
      const fence = match[1];
      const indent = indentOf(line);
      const code: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith(fence)) {
        code.push(lines[i].slice(Math.min(indent, indentOf(lines[i]))));
        i++;
      }
      i++;
      nodes.push(
        <CodeBlock key={key} code={code.join('\n')} language={match[2]} />,
      );
    } else if ((match = HEADING.exec(line))) {
      const level = match[1].length - 1;
      const Heading = HEADINGS[level];
      nodes.push(
        <Heading
          key={key}
          className={cn(
            'mt-6 mb-2 leading-snug font-semibold tracking-tight',
            HEADING_SIZES[Math.min(level, 2)],
          )}
        >
          {inline(match[2])}
        </Heading>,
      );
      i++;
    } else if (RULE.test(line) && !ITEM.test(line)) {
      nodes.push(<hr key={key} className="my-6" />);
      i++;
    } else if (QUOTE.test(line)) {
      const quoted: string[] = [];
      while (i < lines.length && QUOTE.test(lines[i])) {
        quoted.push(lines[i].replace(QUOTE, ''));
        i++;
      }
      nodes.push(
        <blockquote
          key={key}
          className="mb-3 border-l-2 pl-4 text-muted-foreground"
        >
          {blocks(quoted)}
        </blockquote>,
      );
    } else if ((match = ITEM.exec(line))) {
      const ordered = /\d/.test(match[2]);
      const indent = match[1].length;
      const start = ordered ? parseInt(match[2], 10) : 1;
      const items: string[][] = [];
      let loose = false;
      while (i < lines.length) {
        const item = ITEM.exec(lines[i]);
        if (
          !item ||
          item[1].length !== indent ||
          /\d/.test(item[2]) !== ordered
        ) {
          break;
        }
        const content = [lines[i].slice(item[0].length)];
        const contentIndent = item[0].length;
        i++;
        while (i < lines.length) {
          const next = lines[i];
          if (blank(next)) {
            const following = lines[i + 1];
            if (following === undefined || indentOf(following) <= indent) {
              if (following !== undefined && ITEM.test(following)) {
                loose = true;
              }
              break;
            }
            content.push('');
          } else if (indentOf(next) > indent) {
            content.push(next.slice(Math.min(indentOf(next), contentIndent)));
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
        items.push(content);
      }
      const List = ordered ? 'ol' : 'ul';
      nodes.push(
        <List
          key={key}
          start={start === 1 ? undefined : start}
          className={cn(
            'mb-3 pl-6 marker:text-muted-foreground [&_li+li]:mt-1.5 [&_li>ol]:mt-1.5 [&_li>p]:mb-2 [&_li>ul]:mt-1.5',
            ordered ? 'list-decimal' : 'list-disc [&_ul]:list-[circle]',
          )}
        >
          {items.map((content, index) => (
            <li key={index}>{blocks(content, !loose)}</li>
          ))}
        </List>,
      );
    } else if (
      line.includes('|') &&
      i + 1 < lines.length &&
      TABLE_DIVIDER.test(lines[i + 1]) &&
      lines[i + 1].includes('-')
    ) {
      const head = cells(line);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && lines[i].includes('|') && !blank(lines[i])) {
        rows.push(cells(lines[i]));
        i++;
      }
      nodes.push(
        <div key={key} className="mb-3 overflow-x-auto rounded-md border">
          <table className="w-full border-collapse text-[0.84375rem]">
            <thead className="bg-muted">
              <tr>
                {head.map((cell, index) => (
                  <th
                    key={index}
                    className="px-3 py-2 text-left font-medium whitespace-nowrap"
                  >
                    {inline(cell)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, index) => (
                <tr key={index} className="border-t">
                  {row.map((cell, column) => (
                    <td key={column} className="px-3 py-2 align-top">
                      {inline(cell)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
    } else {
      const paragraph: string[] = [];
      while (i < lines.length && !blank(lines[i])) {
        if (paragraph.length && startsBlock(lines[i])) break;
        paragraph.push(lines[i].trim());
        i++;
      }
      const content = inline(paragraph.join('\n'));
      if (!nodes.length) lonePara = content;
      nodes.push(
        <p key={key} className="mb-3">
          {content}
        </p>,
      );
    }
  }
  if (tight && lonePara) {
    return [<Fragment key="lone">{lonePara}</Fragment>, ...nodes.slice(1)];
  }
  return nodes;
}

/** Longer code shows this many lines until the reader asks for all. */
const CODE_LINES = 24;

/** Languages that are prose, so naming them says nothing. */
const PROSE = new Set(['markdown', 'md', 'text', 'txt', 'plain', 'plaintext']);

const KEYWORDS = new Set(
  (
    'async await break case catch class const continue def default del do ' +
    'elif else enum export extends false finally fn for from func function ' +
    'if impl import in interface is let match new nil none not null or ' +
    'package pass pub raise return self static struct super switch this ' +
    'throw true try type var void while with yield'
  ).split(' '),
);

const TOKENS =
  /((?:^|\s)(?:\/\/|#|--\s).*|\/\*[\s\S]*?\*\/)|("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|\b([A-Za-z_]\w*)\b/gm;

/**
 * Monochrome highlighting: comments and strings in two greys, keywords in
 * medium weight. Colour is for state, not for code.
 */
function highlight(code: string): React.ReactNode[] {
  const nodes: React.ReactNode[] = [];
  let last = 0;
  for (const match of code.matchAll(TOKENS)) {
    const [text, comment, string, word] = match;
    if (word !== undefined && !KEYWORDS.has(word)) continue;
    if (match.index > last) nodes.push(code.slice(last, match.index));
    last = match.index + text.length;
    const className = comment
      ? 'text-muted-foreground'
      : string
        ? 'text-foreground/70'
        : 'font-medium';
    nodes.push(
      <span key={match.index} className={className}>
        {text}
      </span>,
    );
  }
  nodes.push(code.slice(last));
  return nodes;
}

function CodeBlock({code, language}: {code: string; language: string}) {
  const [wrap, setWrap] = useState(false);
  const [all, setAll] = useState(false);
  const lines = code.split('\n');
  const folded = !all && lines.length > CODE_LINES;
  const named = language && !PROSE.has(language.toLowerCase());
  return (
    <div className="mb-3 overflow-hidden rounded-md border bg-muted">
      <div className="flex h-9 items-center gap-1 pr-1 pl-4">
        <span className="flex-1 font-mono text-xs text-muted-foreground">
          {named ? language : ''}
        </span>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Wrap lines"
          title="Wrap lines"
          aria-pressed={wrap}
          onClick={() => setWrap(value => !value)}
          className={cn(
            'text-muted-foreground hover:text-foreground',
            wrap && 'text-foreground',
          )}
        >
          <WrapTextIcon />
        </Button>
        <CopyButton text={code} label="Copy code" />
      </div>
      <div className="relative">
        <pre
          className={cn(
            'px-4 py-3 font-mono text-[0.8125rem] leading-[1.6]',
            wrap ? 'break-words whitespace-pre-wrap' : 'overflow-x-auto',
          )}
        >
          <code>
            {highlight(folded ? lines.slice(0, CODE_LINES).join('\n') : code)}
          </code>
        </pre>
        {folded && (
          <div className="absolute inset-x-0 bottom-0 flex justify-center bg-linear-to-b from-transparent to-muted to-55% pt-12 pb-2">
            <Button variant="ghost" size="sm" onClick={() => setAll(true)}>
              Show all {lines.length} lines
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}

/** Renders a model's Markdown. */
function Markdown({text, className}: {text: string; className?: string}) {
  return (
    <div
      className={cn(
        'text-[0.9375rem] leading-[1.65] break-words [&>:first-child]:mt-0 [&>:last-child]:mb-0',
        className,
      )}
    >
      {blocks(text.replace(/\r\n?/g, '\n').split('\n'))}
    </div>
  );
}

export {CopyButton, Markdown};
