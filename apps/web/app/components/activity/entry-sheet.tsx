import {BracesIcon} from 'lucide-react';
import {useState} from 'react';

import {
  Advanced,
  Button,
  DialogDescription,
  DialogTitle,
  humanise,
  RiskMark,
  Skeleton,
  useAdvanced,
} from '@bloom/ui';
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

/** An argument's value as a person reads it. */
function readable(value: unknown): string {
  if (value === '[redacted]') return 'Hidden';
  if (typeof value === 'string') return value;
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (Array.isArray(value) && value.every(item => typeof item !== 'object')) {
    return value.join(', ');
  }
  return JSON.stringify(value);
}

/** What a call returned, in a sentence, or null when nothing came back. */
function resultSentence(result: unknown): string | null {
  if (result === undefined || result === null || result === '') return null;
  if (Array.isArray(result)) {
    return result.length === 1
      ? 'Returned 1 item.'
      : `Returned ${result.length} items.`;
  }
  if (typeof result === 'object') {
    const fields = Object.keys(result).map(key => humanise(key).toLowerCase());
    return fields.length ? `Returned ${fields.join(', ')}.` : null;
  }
  return readable(result);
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
  const [raw, setRaw] = useState(false);
  const advanced = useAdvanced();
  const showRaw = advanced && raw;
  const args = Object.entries(entry?.args ?? {});
  const result =
    call.data?.result !== undefined && call.data.result !== null
      ? call.data.result
      : undefined;
  const sentence = resultSentence(result);
  return (
    <SidePanel
      open={entry !== undefined}
      onOpenChange={open => {
        if (open) return;
        setRaw(false);
        onClose();
      }}
    >
      {entry && (
        <div className="flex flex-col gap-7 p-6">
          <div className="flex items-start gap-3 pr-8">
            <div className="min-w-0 space-y-1">
              <DialogTitle className="text-lg font-semibold tracking-tight">
                {title}
              </DialogTitle>
              <Advanced
                fallback={
                  <DialogDescription className="sr-only">
                    What the call used and what came of it.
                  </DialogDescription>
                }
              >
                <DialogDescription className="truncate font-mono text-xs">
                  {entry.tool}
                </DialogDescription>
              </Advanced>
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
            <Advanced>
              <Fact label="Via">
                <Via actor={entry.actor} />
              </Fact>
            </Advanced>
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
            <Advanced>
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
            </Advanced>
          </dl>
          {(advanced || args.length > 0) && (
            <section className="space-y-2">
              <div className="flex min-h-8 items-center justify-between gap-4">
                <h3 className="text-xs font-medium text-muted-foreground">
                  {showRaw ? 'Arguments · secrets hidden' : 'What it used'}
                </h3>
                <Advanced>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-pressed={raw}
                    className="-mr-3 text-muted-foreground"
                    onClick={() => setRaw(value => !value)}
                  >
                    <BracesIcon />
                    Raw
                  </Button>
                </Advanced>
              </div>
              {showRaw ? (
                <Json value={entry.args} what="Arguments" />
              ) : args.length > 0 ? (
                <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5 text-[0.8125rem]">
                  {args.map(([name, value]) => (
                    <div key={name} className="contents">
                      <dt className="text-muted-foreground">
                        {humanise(name)}
                      </dt>
                      <dd className="break-words whitespace-pre-wrap">
                        {readable(value)}
                      </dd>
                    </div>
                  ))}
                </dl>
              ) : (
                <p className="text-[0.8125rem] text-muted-foreground">
                  Nothing.
                </p>
              )}
            </section>
          )}
          {showRaw && mine && result !== undefined && (
            <section className="space-y-2">
              <h3 className="text-xs font-medium text-muted-foreground">
                Result
              </h3>
              <Json value={result} what="Result" />
            </section>
          )}
          {mine && (call.isPending || call.data?.error || !showRaw) && (
            <section className="space-y-2">
              <h3 className="text-xs font-medium text-muted-foreground">
                {call.data?.error ? 'Error' : 'What came of it'}
              </h3>
              {call.isPending ? (
                <Skeleton className="h-12 rounded-xl" />
              ) : call.data?.error ? (
                <p className="rounded-xl bg-destructive/10 px-4 py-3 break-words text-destructive">
                  {/* Core ends an error with its `(code)`, for Advanced. */}
                  {advanced
                    ? call.data.error
                    : call.data.error.replace(/\s*\([a-z_]+\)$/, '')}
                </p>
              ) : (
                <p className="break-words whitespace-pre-wrap text-muted-foreground">
                  {sentence ?? 'Nothing returned.'}
                </p>
              )}
            </section>
          )}
        </div>
      )}
    </SidePanel>
  );
}
