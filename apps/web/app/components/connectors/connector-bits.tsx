import {GlobeIcon, UserIcon} from 'lucide-react';

import {BrandLogo, cn, type BrandName} from '@bloom/ui';
import type {Connector, Me} from '~/data/types';

/** The host of a URL, or the URL itself if it is not one. */
export function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

/** The logo a connector's server is known by; the MCP mark otherwise. */
export function brandOf(url: string): BrandName {
  const host = hostOf(url);
  if (/(^|\.)github(copilot)?\.com$/.test(host)) return 'github';
  if (/(^|\.)huggingface\.co$/.test(host)) return 'huggingface';
  return 'mcp';
}

export function ConnectorLogo({
  url,
  size = 36,
}: {
  url: string;
  size?: 20 | 36 | 64;
}) {
  return <BrandLogo name={brandOf(url)} size={size} />;
}

/** Whether the person may change a connector: theirs, or they manage. */
export function canChange(connector: Connector, me: Me): boolean {
  return (
    connector.owner_id === me.id || me.permissions.includes('connectors:manage')
  );
}

export function ScopeChip({
  shared,
  className,
}: {
  shared: boolean;
  className?: string;
}) {
  const Icon = shared ? GlobeIcon : UserIcon;
  return (
    <span
      className={cn(
        'inline-flex h-6 shrink-0 items-center gap-1.5 rounded-full border px-2.5 text-xs text-muted-foreground [&_svg]:size-3',
        className,
      )}
    >
      <Icon aria-hidden />
      {shared ? 'Everyone' : 'Just me'}
    </span>
  );
}

/** `12 tools · 4 write`: how many tools, and how many change something. */
export function toolSummary(connector: Connector): string {
  const total = connector.tools.length;
  if (!total) return 'No tools';
  const writes = connector.tools.filter(tool => !tool.read).length;
  const tools = total === 1 ? '1 tool' : `${total} tools`;
  return writes ? `${tools} · ${writes} write` : tools;
}

/** `GitHub Tools` → `github-tools`: a name core accepts. */
export function slugOf(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 40);
}

/** A name from a URL's host: `mcp.linear.app` → `linear`. */
export function nameFromUrl(url: string): string {
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return '';
  }
  const generic = ['www', 'mcp', 'api', 'com', 'app', 'io', 'dev', 'sse'];
  // An address or localhost says nothing; its path may: `/notes/mcp`.
  const words = /^[\d.[\]:]+$|^localhost$/.test(parsed.hostname)
    ? parsed.pathname.split('/')
    : parsed.hostname.split('.');
  return slugOf(words.find(word => word && !generic.includes(word)) ?? '');
}
