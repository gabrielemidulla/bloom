import {
  CheckIcon,
  EyeIcon,
  HandIcon,
  LockIcon,
  ZapIcon,
  type LucideIcon,
} from 'lucide-react';
import {useState} from 'react';

import {
  Advanced,
  cn,
  DecisionControl,
  RiskMark,
  Skeleton,
  Spinner,
} from '@bloom/ui';
import {ErrorState} from '@bloom/ui/page';
import {AREAS, PERMISSION_COPY} from '~/components/people/areas';
import {
  useAgentGrants,
  useCurrentUser,
  useTools,
  useUpdateAgentGrants,
} from '~/data/queries';
import type {AgentGrant} from '~/data/types';

import {
  choose,
  fromBody,
  modeOf,
  onlyDestructive,
  presetGrants,
  presetOf,
  rowsFor,
  toBody,
  topRisk,
  type GrantRow,
  type Grants,
  type Mode,
  type Preset,
} from './grants';

const PRESETS: Array<{
  id: Preset;
  icon: LucideIcon;
  label: string;
  hint: string;
}> = [
  {
    id: 'read-only',
    icon: EyeIcon,
    label: 'Read only',
    hint: 'Looks things up. Changes nothing.',
  },
  {
    id: 'ask-first',
    icon: HandIcon,
    label: 'Ask first',
    hint: 'Asks you before every change.',
  },
  {
    id: 'trusted',
    icon: ZapIcon,
    label: 'Trusted',
    hint: 'Acts without asking. Deletes still ask.',
  },
];

function PresetCards({
  current,
  disabled,
  onPick,
}: {
  current: Preset | 'custom';
  disabled: boolean;
  onPick: (preset: Preset) => void;
}) {
  return (
    <div
      role="radiogroup"
      aria-label="Presets"
      className="grid gap-3 sm:grid-cols-3"
    >
      {PRESETS.map(preset => {
        const checked = current === preset.id;
        return (
          <button
            key={preset.id}
            type="button"
            role="radio"
            aria-checked={checked}
            disabled={disabled}
            onClick={() => onPick(preset.id)}
            className={cn(
              'group relative flex items-start gap-3 rounded-xl border bg-card p-4 text-left transition-[border-color,background-color,box-shadow] duration-(--duration-fast) ease-out hover:border-foreground/25 disabled:pointer-events-none disabled:opacity-50 sm:flex-col sm:gap-4',
              checked && 'border-foreground shadow-xs hover:border-foreground',
            )}
          >
            <span
              className={cn(
                'flex size-9 shrink-0 items-center justify-center rounded-md bg-muted transition-colors duration-(--duration-fast) [&_svg]:size-4',
                checked && 'bg-foreground text-background',
              )}
            >
              <preset.icon aria-hidden />
            </span>
            <span className="min-w-0 space-y-0.5">
              <span className="block font-medium">{preset.label}</span>
              <span className="block text-caption text-muted-foreground">
                {preset.hint}
              </span>
            </span>
            {checked && (
              <CheckIcon
                aria-hidden
                className="absolute top-4 right-4 size-4 motion-enter"
              />
            )}
          </button>
        );
      })}
    </div>
  );
}

function rowHint(row: GrantRow, count: number): string {
  const copy = PERMISSION_COPY[row.permission]?.agentHint ?? '';
  if (!row.held) return copy;
  const tools =
    count === 0 ? 'No tools yet' : count === 1 ? '1 tool' : `${count} tools`;
  return copy ? `${copy} · ${tools}` : tools;
}

function GrantRowView({
  row,
  count,
  mode,
  agent,
  onChange,
}: {
  row: GrantRow;
  count: number;
  mode: Mode;
  agent: boolean;
  onChange: (mode: Mode) => void;
}) {
  const copy = PERMISSION_COPY[row.permission];
  const roleSays = 'Your role doesn’t allow this.';
  const locked: Partial<Record<Mode, string>> = !row.held
    ? {ask: roleSays, allow: roleSays}
    : !agent
      ? {
          deny: 'The assistant can’t act for you.',
          ask: 'The assistant can’t act for you.',
          allow: 'The assistant can’t act for you.',
        }
      : onlyDestructive(row)
        ? {allow: 'Deleting always asks first.'}
        : {};
  const deletes = row.held && row.risks.includes('destructive');
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-3 py-3.5">
      {/* Red is for a delete about to happen, not a kind of permission. */}
      <RiskMark risk={topRisk(row)} className="w-4 text-muted-foreground" />
      <div className="min-w-0 flex-1 basis-56">
        <p className={cn('font-medium', !row.held && 'text-muted-foreground')}>
          {copy?.label ?? row.permission}
        </p>
        <p className="text-caption text-muted-foreground">
          {rowHint(row, count)}
          {deletes && !onlyDestructive(row) && ' · Deleting always asks'}
        </p>
      </div>
      <DecisionControl
        label={copy?.label ?? row.permission}
        value={mode}
        locked={locked}
        onChange={onChange}
        className="w-full sm:w-auto"
      />
    </li>
  );
}

/**
 * What the assistant may do for the signed-in person: presets, and a
 * Deny, Ask or Allow choice per permission. Saves as soon as it changes.
 */
export function GrantEditor() {
  const me = useCurrentUser();
  const grantsQuery = useAgentGrants();
  const toolsQuery = useTools();
  const update = useUpdateAgentGrants();
  const [draft, setDraft] = useState<Grants>();

  if (grantsQuery.isError || toolsQuery.isError) {
    return (
      <ErrorState
        error={(grantsQuery.error ?? toolsQuery.error) as Error}
        onRetry={() => {
          void grantsQuery.refetch();
          void toolsQuery.refetch();
        }}
      />
    );
  }
  if (!grantsQuery.data || !toolsQuery.data) {
    return (
      <div className="space-y-6">
        <div className="grid gap-3 sm:grid-cols-3">
          {[0, 1, 2].map(i => (
            <Skeleton key={i} className="h-32 rounded-xl" />
          ))}
        </div>
        <Skeleton className="h-72 rounded-xl" />
      </div>
    );
  }

  const tools = toolsQuery.data;
  const rows = rowsFor(me.permissions, tools);
  const agent = me.permissions.includes('agent:use');
  const grants = draft ?? fromBody(grantsQuery.data.grants, rows);
  const preset = presetOf(grants, rows, agent);

  function save(next: Grants) {
    setDraft(next);
    // Rows only hold permissions from core's catalog.
    update.mutate(toBody(next, rows, agent) as AgentGrant[]);
  }

  return (
    <div className="space-y-8">
      {!agent && (
        <p className="flex items-center gap-2.5 rounded-xl bg-muted px-4 py-3 text-muted-foreground">
          <LockIcon className="size-4 shrink-0" />
          Your role doesn’t let the assistant act for you. Ask someone who
          manages people.
        </p>
      )}
      <div className="space-y-3">
        <div className="flex h-5 items-center justify-between gap-4">
          <h3 className="text-xs font-medium text-muted-foreground">Preset</h3>
          <p
            aria-live="polite"
            className="flex items-center gap-1.5 text-xs text-muted-foreground"
          >
            {update.isPending ? (
              <>
                <Spinner className="size-3" />
                Saving
              </>
            ) : update.isError ? (
              <span className="text-destructive">Not saved. Try again.</span>
            ) : update.isSuccess ? (
              <>
                <CheckIcon className="size-3" />
                Saved
              </>
            ) : preset === 'custom' ? (
              'Custom'
            ) : null}
          </p>
        </div>
        <PresetCards
          current={preset}
          disabled={!agent}
          onPick={next => save(presetGrants(next, rows, agent))}
        />
      </div>
      {/* A choice per permission is the machinery under a preset. */}
      <Advanced>
        {AREAS.map(area => {
          const areaRows = rows.filter(row =>
            area.permissions.includes(row.permission),
          );
          if (!areaRows.length) return null;
          return (
            <section key={area.id} aria-labelledby={`grants-${area.id}`}>
              <h3
                id={`grants-${area.id}`}
                className="flex items-center gap-2 text-xs font-medium text-muted-foreground [&_svg]:size-3.5"
              >
                <area.icon aria-hidden />
                {area.label}
              </h3>
              <ul className="mt-1 divide-y">
                {areaRows.map(row => (
                  <GrantRowView
                    key={row.permission}
                    row={row}
                    count={
                      tools.filter(tool => tool.permission === row.permission)
                        .length
                    }
                    mode={modeOf(row, grants, agent)}
                    agent={agent}
                    onChange={mode => save(choose(grants, row, mode))}
                  />
                ))}
              </ul>
            </section>
          );
        })}
      </Advanced>
    </div>
  );
}
