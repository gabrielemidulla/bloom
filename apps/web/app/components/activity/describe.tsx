import {
  BanIcon,
  BoxIcon,
  CheckIcon,
  CircleAlertIcon,
  CircleSlashIcon,
  HandIcon,
  KeyRoundIcon,
  LoaderCircleIcon,
  TerminalIcon,
  TimerOffIcon,
  type LucideIcon,
} from 'lucide-react';

import {BrandLogo, brandLabel, cn, type BrandName} from '@bloom/ui';
import {BloomIcon} from '~/components/brand';
import {clientOf} from '~/components/settings/clients';
import type {AuditEntry} from '~/data/types';

/** How long a call waits for approval before core lets it expire. */
const APPROVAL_MS = 10 * 60_000;

/** Whether a call still waits: core marks it expired only when asked. */
export function isWaiting(entry: AuditEntry, now = Date.now()): boolean {
  return (
    entry.outcome === 'awaiting_approval' &&
    new Date(entry.at).getTime() + APPROVAL_MS > now
  );
}

export function expiresAt(entry: AuditEntry): number {
  return new Date(entry.at).getTime() + APPROVAL_MS;
}

interface Result {
  icon: LucideIcon;
  label: string;
  tone: 'muted' | 'strong' | 'destructive';
  spin?: boolean;
}

/** What came of a call, in a word and an icon. */
export function resultOf(entry: AuditEntry, now = Date.now()): Result {
  switch (entry.outcome) {
    case 'ok':
      return entry.approved_by
        ? {icon: HandIcon, label: 'Approved', tone: 'strong'}
        : {icon: CheckIcon, label: 'Allowed', tone: 'muted'};
    case 'error':
      return {icon: CircleAlertIcon, label: 'Failed', tone: 'destructive'};
    case 'denied':
      return entry.approved_by
        ? {icon: BanIcon, label: 'Denied', tone: 'strong'}
        : {icon: BanIcon, label: 'Refused', tone: 'strong'};
    case 'invalid':
      return {icon: CircleSlashIcon, label: 'Invalid', tone: 'muted'};
    case 'running':
      return {
        icon: LoaderCircleIcon,
        label: 'Running',
        tone: 'muted',
        spin: true,
      };
    case 'awaiting_approval':
      return isWaiting(entry, now)
        ? {icon: HandIcon, label: 'Waiting', tone: 'strong'}
        : {icon: TimerOffIcon, label: 'Expired', tone: 'muted'};
    case 'expired':
      return {icon: TimerOffIcon, label: 'Expired', tone: 'muted'};
  }
}

export function ResultMark({
  entry,
  showLabel = true,
}: {
  entry: AuditEntry;
  showLabel?: boolean;
}) {
  const result = resultOf(entry);
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 text-[0.8125rem] whitespace-nowrap [&_svg]:size-4 [&_svg]:stroke-[1.75]',
        result.tone === 'muted' && 'text-muted-foreground',
        result.tone === 'destructive' && 'text-destructive',
      )}
    >
      <result.icon
        aria-hidden={showLabel}
        aria-label={showLabel ? undefined : result.label}
        className={cn(result.spin && 'animate-spin')}
      />
      {showLabel && result.label}
    </span>
  );
}

/** Who made the call for the person: the assistant, a module, a token. */
export function viaOf(actor: string): {
  label: string;
  brand?: BrandName;
  icon?: LucideIcon;
  bloom?: boolean;
} {
  if (actor === 'user') return {label: 'Direct', icon: TerminalIcon};
  if (actor === 'chat') return {label: 'Assistant', bloom: true};
  const token = /^token:(.*?)(?: \((.*)\))?$/.exec(actor);
  if (token) {
    const [, name, client = ''] = token;
    const brand = clientOf(client, name);
    return brand
      ? {label: brandLabel(brand), brand}
      : {label: client || name, icon: KeyRoundIcon};
  }
  return {label: actor.charAt(0).toUpperCase() + actor.slice(1), icon: BoxIcon};
}

export function Via({
  actor,
  showLabel = true,
}: {
  actor: string;
  showLabel?: boolean;
}) {
  const via = viaOf(actor);
  return (
    <span className="inline-flex min-w-0 items-center gap-2 text-[0.8125rem]">
      {via.brand ? (
        <BrandLogo name={via.brand} size={20} />
      ) : via.bloom ? (
        <span className="flex size-5 shrink-0 items-center justify-center rounded-sm border bg-card">
          <BloomIcon className="size-3" />
        </span>
      ) : via.icon ? (
        <span className="flex size-5 shrink-0 items-center justify-center rounded-sm border bg-card text-muted-foreground">
          <via.icon className="size-3" />
        </span>
      ) : null}
      {showLabel && <span className="truncate">{via.label}</span>}
    </span>
  );
}

// Arguments arrive sorted by key, so the first one is rarely the object.
const NAMING_KEYS = ['title', 'name', 'path', 'query', 'repo', 'id'];

/** The call's object in a few words: its naming argument, else the first. */
export function targetOf(entry: AuditEntry): string {
  const args = entry.args;
  const keys = [
    ...NAMING_KEYS.filter(key => key in args),
    ...Object.keys(args),
  ];
  for (const key of keys) {
    const value = args[key];
    if (typeof value === 'string' && value && value !== '[redacted]') {
      return value.length > 48 ? `${value.slice(0, 47)}…` : value;
    }
    if (typeof value === 'number') return String(value);
  }
  return '';
}
