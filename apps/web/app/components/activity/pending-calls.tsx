import {ShieldQuestionIcon, TriangleAlertIcon} from 'lucide-react';
import {toast} from 'sonner';

import {Button, cn, RiskMark, Spinner} from '@bloom/ui';
import {SectionLabel} from '@bloom/ui/page';
import {
  useApproveToolCall,
  useCurrentUser,
  useDenyToolCall,
} from '~/data/queries';
import type {AuditEntry} from '~/data/types';
import {formatRelative} from '~/lib/format';

import {expiresAt, targetOf, Via} from './describe';

function PendingCard({
  entry,
  title,
  who,
  onOpen,
}: {
  entry: AuditEntry;
  title: string;
  who: string;
  onOpen: () => void;
}) {
  const me = useCurrentUser();
  const approve = useApproveToolCall();
  const deny = useDenyToolCall();
  const mine = entry.user_id === me.id;
  const destructive = entry.risk === 'destructive';
  const target = targetOf(entry);
  const busy = approve.isPending || deny.isPending;

  function decide(allow: boolean) {
    const action = allow ? approve : deny;
    action.mutate(entry.id, {
      onSuccess: call => {
        if (!allow) toast(`Denied · ${title}`);
        else if (call.status === 'ok') toast.success(`Allowed · ${title} ran`);
        else
          toast.error(`${title} didn’t run`, {
            description: call.error ?? undefined,
          });
      },
    });
  }

  return (
    <li
      className={cn(
        'flex flex-wrap items-center gap-x-4 gap-y-3 rounded-xl border bg-card px-4 py-3.5 shadow-xs motion-enter',
        destructive && 'border-destructive/40',
      )}
    >
      <span
        className={cn(
          'flex size-9 shrink-0 items-center justify-center rounded-md bg-muted [&_svg]:size-4',
          destructive && 'bg-destructive/10 text-destructive',
        )}
      >
        {destructive ? <TriangleAlertIcon /> : <ShieldQuestionIcon />}
      </span>
      <button
        type="button"
        onClick={onOpen}
        className="min-w-0 flex-1 basis-56 text-left"
      >
        <p className="flex items-center gap-2 font-medium">
          <span className="truncate">
            {mine ? 'Bloom wants to' : `For ${who}:`} {title.toLowerCase()}
          </span>
          <RiskMark risk={entry.risk} />
        </p>
        <p className="flex min-w-0 items-center gap-2 text-[0.8125rem] text-muted-foreground">
          <Via actor={entry.actor} />
          <span aria-hidden>·</span>
          {target && (
            <>
              <span className="truncate font-mono text-xs max-sm:hidden">
                {target}
              </span>
              <span aria-hidden className="max-sm:hidden">
                ·
              </span>
            </>
          )}
          <span className="shrink-0">
            expires {formatRelative(new Date(expiresAt(entry)).toISOString())}
          </span>
        </p>
      </button>
      {mine ? (
        <div className="flex gap-2 max-sm:w-full max-sm:[&>*]:flex-1">
          <Button
            variant="secondary"
            size="sm"
            disabled={busy}
            onClick={() => decide(false)}
          >
            {deny.isPending && <Spinner />}
            Deny
          </Button>
          <Button
            variant={destructive ? 'destructive' : 'default'}
            size="sm"
            disabled={busy}
            onClick={() => decide(true)}
          >
            {approve.isPending && <Spinner />}
            {destructive ? 'Delete' : 'Allow once'}
          </Button>
        </div>
      ) : (
        <span className="text-[0.8125rem] text-muted-foreground">
          Waiting for {who}
        </span>
      )}
    </li>
  );
}

/** Calls waiting for approval, newest first, pinned above the log. */
export function PendingCalls({
  entries,
  titleOf,
  nameOf,
  onOpen,
}: {
  entries: AuditEntry[];
  titleOf: (tool: string) => string;
  nameOf: (userId: string | null) => string;
  onOpen: (entry: AuditEntry) => void;
}) {
  if (!entries.length) return null;
  return (
    <section aria-label="Waiting for approval" className="mb-8">
      <SectionLabel icon={<ShieldQuestionIcon />}>
        Waiting for approval · {entries.length}
      </SectionLabel>
      <ul className="space-y-2">
        {entries.map(entry => (
          <PendingCard
            key={entry.id}
            entry={entry}
            title={titleOf(entry.tool)}
            who={nameOf(entry.user_id)}
            onOpen={() => onOpen(entry)}
          />
        ))}
      </ul>
    </section>
  );
}
