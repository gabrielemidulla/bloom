import {DialogDescription, DialogTitle, RiskMark, Skeleton} from '@bloom/ui';
import {CopyButton, SidePanel} from '~/components/settings/parts';
import {useCurrentUser, useToolCall} from '~/data/queries';
import type {AuditEntry} from '~/data/types';

import {ResultMark, Via} from './describe';

function Json({value, what}: {value: unknown; what: string}) {
  const text = JSON.stringify(value, null, 2);
  return (
    <div className="relative">
      <pre className="max-h-72 overflow-auto rounded-xl bg-muted px-4 py-3 pr-12 font-mono text-xs leading-relaxed break-words whitespace-pre-wrap">
        {text}
      </pre>
      <CopyButton
        value={text}
        what={what}
        label={null}
        className="absolute top-2 right-2 border-0 bg-transparent shadow-none"
      />
    </div>
  );
}

function Fact({label, children}: {label: string; children: React.ReactNode}) {
  return (
    <div className="flex items-center justify-between gap-4 py-2.5">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 truncate text-right">{children}</dd>
    </div>
  );
}

/** A call in full: who, how, with what, and what came of it. */
export function EntrySheet({
  entry,
  title,
  nameOf,
  onClose,
}: {
  entry?: AuditEntry;
  title: string;
  nameOf: (userId: string | null) => string;
  onClose: () => void;
}) {
  const me = useCurrentUser();
  // Only your own calls can be read back with their result.
  const mine = entry !== undefined && entry.user_id === me.id;
  const call = useToolCall(entry?.id ?? '', mine);
  return (
    <SidePanel
      open={entry !== undefined}
      onOpenChange={open => !open && onClose()}
    >
      {entry && (
        <div className="flex flex-col gap-7 p-6">
          <div className="flex items-start gap-3 pr-8">
            <div className="min-w-0 space-y-1">
              <DialogTitle className="text-lg font-semibold tracking-tight">
                {title}
              </DialogTitle>
              <DialogDescription className="truncate font-mono text-xs">
                {entry.tool}
              </DialogDescription>
            </div>
          </div>
          <dl className="divide-y border-y text-[0.8125rem]">
            <Fact label="Result">
              <ResultMark entry={entry} />
            </Fact>
            <Fact label="When">
              {new Date(entry.at).toLocaleString('en', {
                dateStyle: 'medium',
                timeStyle: 'medium',
              })}
            </Fact>
            <Fact label="Who">{nameOf(entry.user_id)}</Fact>
            <Fact label="Via">
              <Via actor={entry.actor} />
            </Fact>
            <Fact label="Risk">
              <RiskMark risk={entry.risk} showLabel />
            </Fact>
            {entry.approved_by && (
              <Fact
                label={entry.outcome === 'denied' ? 'Denied by' : 'Approved by'}
              >
                {nameOf(entry.approved_by)}
              </Fact>
            )}
            {entry.ms !== null && (
              <Fact label="Took">
                {entry.ms < 1000
                  ? `${entry.ms} ms`
                  : `${(entry.ms / 1000).toFixed(1)} s`}
              </Fact>
            )}
            {entry.run_id && (
              <Fact label="Run">
                <span className="font-mono text-xs">{entry.run_id}</span>
              </Fact>
            )}
          </dl>
          <section className="space-y-2">
            <h3 className="text-xs font-medium text-muted-foreground">
              Arguments · secrets hidden
            </h3>
            <Json value={entry.args} what="Arguments" />
          </section>
          {mine && (
            <section className="space-y-2">
              <h3 className="text-xs font-medium text-muted-foreground">
                {call.data?.error ? 'Error' : 'Result'}
              </h3>
              {call.isPending ? (
                <Skeleton className="h-20 rounded-xl" />
              ) : call.data?.error ? (
                <p className="rounded-xl bg-destructive/10 px-4 py-3 break-words text-destructive">
                  {call.data.error}
                </p>
              ) : call.data?.result !== undefined &&
                call.data.result !== null ? (
                <Json value={call.data.result} what="Result" />
              ) : (
                <p className="text-muted-foreground">Nothing returned.</p>
              )}
            </section>
          )}
        </div>
      )}
    </SidePanel>
  );
}
