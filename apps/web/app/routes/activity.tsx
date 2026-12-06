import {DownloadIcon, ScrollTextIcon} from 'lucide-react';
import {useState} from 'react';
import {useSearchParams} from 'react-router';

import {
  Advanced,
  Avatar,
  Button,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Skeleton,
  Spinner,
  Tooltip,
  useAdvanced,
} from '@bloom/ui';
import {EmptyState, ErrorState} from '@bloom/ui/page';
import {
  isWaiting,
  ResultMark,
  useTargetOf,
  Via,
} from '~/components/activity/describe';
import {EntrySheet} from '~/components/activity/entry-sheet';
import {PendingCalls} from '~/components/activity/pending-calls';
import {TopBarActions, useCrumbs} from '~/components/shell/crumbs';
import {
  useAudit,
  useCan,
  useConnectors,
  useCurrentUser,
  usePendingCalls,
  useTools,
  useUsers,
  type AuditFilters,
} from '~/data/queries';
import type {AuditEntry} from '~/data/types';
import {formatRelative} from '~/lib/format';

const ALL = 'all';

const RESULTS: Array<{
  value: NonNullable<AuditFilters['outcome']>;
  label: string;
}> = [
  {value: 'ok', label: 'Ran'},
  {value: 'error', label: 'Failed'},
  {value: 'denied', label: 'Denied'},
  {value: 'awaiting_approval', label: 'Waiting'},
  {value: 'expired', label: 'Expired'},
  {value: 'invalid', label: 'Invalid'},
];

function Filter({
  label,
  value,
  onChange,
  children,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  children: React.ReactNode;
}) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger
        aria-label={label}
        className="h-9 w-auto min-w-36 rounded-full max-sm:flex-1"
      >
        <SelectValue />
      </SelectTrigger>
      <SelectContent>{children}</SelectContent>
    </Select>
  );
}

function download(entries: AuditEntry[]) {
  const blob = new Blob([JSON.stringify(entries, null, 2)], {
    type: 'application/json',
  });
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = `bloom-activity-${new Date().toISOString().slice(0, 10)}.json`;
  link.click();
  URL.revokeObjectURL(link.href);
}

function Row({
  entry,
  title,
  name,
  avatar,
  onOpen,
}: {
  entry: AuditEntry;
  title: string;
  name: string;
  avatar: string;
  onOpen: () => void;
}) {
  const target = useTargetOf()(entry.args);
  const when = new Date(entry.at).toLocaleString('en', {
    dateStyle: 'medium',
    timeStyle: 'short',
  });
  return (
    <li>
      <button
        type="button"
        onClick={onOpen}
        className="grid w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-0.5 px-2 py-2.5 text-left transition-colors duration-(--duration-fast) ease-out hover:bg-accent/60 md:h-11 md:grid-cols-[6.5rem_9rem_8rem_minmax(0,1fr)_minmax(0,12rem)_6.5rem] md:py-0"
      >
        <Tooltip label={when}>
          <span className="text-caption text-muted-foreground tabular-nums max-md:hidden">
            {formatRelative(entry.at)}
          </span>
        </Tooltip>
        <span className="flex min-w-0 items-center gap-2 text-caption max-md:hidden">
          <Avatar name={avatar} className="size-5 text-tiny" />
          <span className="truncate">{name}</span>
        </span>
        <span className="max-md:hidden">
          <Via actor={entry.actor} />
        </span>
        <span className="min-w-0 truncate max-md:font-medium">
          <Advanced fallback={title}>
            <span className="md:hidden">{title}</span>
            <code className="font-mono text-xs max-md:hidden">
              {entry.tool}
            </code>
          </Advanced>
        </span>
        <span className="truncate text-caption text-muted-foreground max-md:hidden">
          {target}
        </span>
        <span className="justify-self-end max-md:row-span-2">
          <ResultMark entry={entry} />
        </span>
        <span className="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground md:hidden">
          <Via actor={entry.actor} showLabel={false} />
          <span className="truncate">
            {name} · {formatRelative(entry.at)}
            {target && ` · ${target}`}
          </span>
        </span>
      </button>
    </li>
  );
}

export default function Activity() {
  useCrumbs({label: 'Activity'});
  const me = useCurrentUser();
  const everyone = useCan('audit:read');
  const people = useCan('users:manage');
  const [params, setParams] = useSearchParams();
  const [open, setOpen] = useState<AuditEntry>();
  const advanced = useAdvanced();
  const filters: AuditFilters = {
    user_id: params.get('who') ?? undefined,
    // A filter Simple has no control for must not narrow what it shows.
    tool: (advanced && params.get('source')) || undefined,
    outcome: (params.get('result') as AuditFilters['outcome']) ?? undefined,
  };
  const audit = useAudit(filters);
  const pending = usePendingCalls();
  const tools = useTools();
  const users = useUsers(people);
  const connectors = useConnectors();
  const usersList = people ? (users.data ?? []) : [];

  function set(key: string, value: string) {
    setParams(
      previous => {
        const next = new URLSearchParams(previous);
        if (value === ALL) next.delete(key);
        else next.set(key, value);
        return next;
      },
      {replace: true},
    );
  }

  const titleOf = (tool: string) =>
    tools.data?.find(item => item.name === tool)?.title ??
    tool.split('.').at(-1)?.replaceAll('_', ' ') ??
    tool;
  const nameOf = (id: string | null) =>
    id === me.id
      ? 'You'
      : (usersList.find(user => user.id === id)?.name ??
        (id ? 'Someone' : 'Deleted user'));

  const waiting = (pending.data?.entries ?? []).filter(entry =>
    isWaiting(entry),
  );
  const waitingIds = new Set(waiting.map(entry => entry.id));
  const entries = (audit.data?.pages ?? [])
    .flatMap(page => page.entries)
    .filter(entry => !waitingIds.has(entry.id));
  const filtered = Boolean(filters.user_id || filters.tool || filters.outcome);

  return (
    <div className="page">
      <TopBarActions>
        <Tooltip label="Download what's shown as JSON">
          <Button
            variant="secondary"
            size="sm"
            disabled={!entries.length}
            onClick={() => download(entries)}
          >
            <DownloadIcon />
            Export
          </Button>
        </Tooltip>
      </TopBarActions>
      <PendingCalls
        entries={waiting}
        titleOf={titleOf}
        nameOf={nameOf}
        onOpen={setOpen}
      />
      <div className="mb-3 flex flex-wrap items-center gap-2">
        {everyone && people && (
          <Filter
            label="Person"
            value={filters.user_id ?? ALL}
            onChange={v => set('who', v)}
          >
            <SelectItem value={ALL}>Everyone</SelectItem>
            {usersList.map(user => (
              <SelectItem key={user.id} value={user.id}>
                {user.id === me.id ? 'You' : user.name}
              </SelectItem>
            ))}
          </Filter>
        )}
        <Advanced>
          <Filter
            label="Source"
            value={filters.tool ?? ALL}
            onChange={v => set('source', v)}
          >
            <SelectItem value={ALL}>All tools</SelectItem>
            <SelectItem value="core.">Bloom</SelectItem>
            <SelectItem value="mcp.">All connectors</SelectItem>
            {(connectors.data ?? []).map(connector => (
              <SelectItem key={connector.id} value={`mcp.${connector.name}.`}>
                {connector.name}
              </SelectItem>
            ))}
          </Filter>
        </Advanced>
        <Filter
          label="Result"
          value={filters.outcome ?? ALL}
          onChange={v => set('result', v)}
        >
          <SelectItem value={ALL}>Any result</SelectItem>
          {RESULTS.map(result => (
            <SelectItem key={result.value} value={result.value}>
              {result.label}
            </SelectItem>
          ))}
        </Filter>
      </div>
      {audit.isError ? (
        <ErrorState error={audit.error} onRetry={() => audit.refetch()} />
      ) : audit.isPending ? (
        <div className="space-y-1">
          {Array.from({length: 8}, (_, i) => (
            <Skeleton key={i} className="h-11 rounded-lg" />
          ))}
        </div>
      ) : entries.length === 0 ? (
        <EmptyState
          icon={<ScrollTextIcon />}
          title={filtered ? 'Nothing matches' : 'Nothing yet'}
          description={
            filtered
              ? 'Try fewer filters.'
              : 'Everything the assistant does is recorded here.'
          }
          action={
            filtered ? (
              <Button variant="secondary" onClick={() => setParams({})}>
                Clear filters
              </Button>
            ) : undefined
          }
        />
      ) : (
        <>
          <div
            aria-hidden
            className="grid grid-cols-[6.5rem_9rem_8rem_minmax(0,1fr)_minmax(0,12rem)_6.5rem] gap-x-4 border-b px-2 pb-2 text-xs font-medium text-muted-foreground max-md:hidden"
          >
            <span>When</span>
            <span>Who</span>
            <Advanced fallback={<span>From</span>}>
              <span>Via</span>
            </Advanced>
            <Advanced fallback={<span>What</span>}>
              <span>Tool</span>
            </Advanced>
            <Advanced fallback={<span>On</span>}>
              <span>Target</span>
            </Advanced>
            <span className="justify-self-end">Result</span>
          </div>
          <ul
            aria-label="Tool calls"
            className="divide-y border-b max-md:border-t"
          >
            {entries.map(entry => (
              <Row
                key={entry.id}
                entry={entry}
                title={titleOf(entry.tool)}
                name={nameOf(entry.user_id)}
                avatar={
                  entry.user_id === me.id ? me.name : nameOf(entry.user_id)
                }
                onOpen={() => setOpen(entry)}
              />
            ))}
          </ul>
          {audit.hasNextPage && (
            <div className="mt-6 flex justify-center">
              <Button
                variant="secondary"
                disabled={audit.isFetchingNextPage}
                onClick={() => audit.fetchNextPage()}
              >
                {audit.isFetchingNextPage && <Spinner />}
                Show older
              </Button>
            </div>
          )}
        </>
      )}
      <EntrySheet
        entry={open}
        title={open ? titleOf(open.tool) : ''}
        nameOf={nameOf}
        onClose={() => setOpen(undefined)}
      />
    </div>
  );
}
