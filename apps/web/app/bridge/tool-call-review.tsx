import {
  ChevronRightIcon,
  ShieldQuestionIcon,
  TriangleAlertIcon,
} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';
import {stepIntent, useExpiry} from '@bloom/ui/chat';
import {type ToolCallDecision} from '@bloom/ui/protocol';
import {
  Advanced,
  Button,
  cn,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  humanise,
  RiskMark,
  Spinner,
} from '@bloom/ui';

import {BridgeRefusal} from '~/bridge/audio-recorder';
import {approveToolCall, denyToolCall, getToolCall} from '~/data/queries';
import type {ApiError} from '~/data/types';

type ToolCall = Awaited<ReturnType<typeof getToolCall>>;

/** What a call that no longer waits came to, as the module learns it. */
function decided(call: ToolCall): ToolCallDecision {
  if (call.status === 'expired') return 'expired';
  if (call.status === 'denied' || call.status === 'invalid') return 'denied';
  return 'approved';
}

interface Review {
  call: ToolCall;
  resolve(decision: ToolCallDecision): void;
  reject(error: BridgeRefusal): void;
}

/**
 * Shows a tool call a module's assistant wants to make, as core has it,
 * and lets the person approve or deny it. Only the host can: a module's
 * page learns the decision, never a way to make it.
 */
export function useToolCallReview(moduleName: string) {
  const [review, setReview] = useState<Review>();
  // The last call shown stays in the dialog while it closes.
  const [shown, setShown] = useState<ToolCall>();
  const [deciding, setDeciding] = useState<'approve' | 'deny'>();
  const current = useRef<Review>(undefined);
  current.current = review;

  // A review still open ends with the page that asked for it.
  useEffect(
    () => () =>
      current.current?.reject(
        new BridgeRefusal('The page closed.', 'cancelled'),
      ),
    [],
  );

  async function show(id: string): Promise<ToolCallDecision> {
    if (current.current) {
      throw new BridgeRefusal('A tool call is already shown.', 'unavailable');
    }
    let call: ToolCall;
    try {
      call = await getToolCall(id);
    } catch (error) {
      throw new BridgeRefusal((error as ApiError).message, 'unavailable');
    }
    if (call.status !== 'awaiting_approval') return decided(call);
    setShown(call);
    return new Promise((resolve, reject) => setReview({call, resolve, reject}));
  }

  async function decide(choice: 'approve' | 'deny') {
    if (!review) return;
    setDeciding(choice);
    try {
      const call = await (choice === 'approve'
        ? approveToolCall(review.call.id)
        : denyToolCall(review.call.id));
      review.resolve(decided(call));
    } catch (error) {
      review.reject(
        new BridgeRefusal((error as ApiError).message, 'unavailable'),
      );
    } finally {
      setDeciding(undefined);
      setReview(undefined);
    }
  }

  function cancel() {
    review?.reject(new BridgeRefusal('The review was closed.', 'cancelled'));
    setReview(undefined);
  }

  const call = shown;
  const destructive = call?.risk === 'destructive';
  const args = Object.entries(call?.args ?? {});
  // As the thread's request card says it.
  const title = call ? `Bloom wants to ${stepIntent(call.title)}` : '';
  const verb = call?.title.split(' ')[0] ?? 'Allow';
  const expiry = useExpiry(call?.expires_at);
  const dialog = (
    <Dialog
      open={review !== undefined}
      onOpenChange={open => !open && !deciding && cancel()}
    >
      <DialogContent
        className={cn(
          'max-w-md gap-5 outline-none',
          destructive && 'border-destructive/40',
        )}
        // Focus the dialog itself: a ring on a button reads as a choice made.
        onOpenAutoFocus={event => {
          event.preventDefault();
          (event.currentTarget as HTMLElement).focus();
        }}
      >
        <span
          className={cn(
            'flex size-10 items-center justify-center rounded-md bg-muted [&_svg]:size-5',
            destructive && 'bg-destructive/10 text-destructive',
          )}
        >
          {destructive ? <TriangleAlertIcon /> : <ShieldQuestionIcon />}
        </span>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            {call?.description} {moduleName} asks to do it as you.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-3">
          {call && <RiskMark risk={call.risk} showLabel />}
          {args.length > 0 && (
            <details className="group rounded-xl bg-muted">
              <summary className="flex cursor-pointer list-none items-center gap-2 px-4 py-2.5 text-[0.8125rem] text-muted-foreground [&::-webkit-details-marker]:hidden">
                <ChevronRightIcon className="size-3.5 transition-transform group-open:rotate-90" />
                What it used
                <Advanced>
                  <code className="ml-auto font-mono text-xs">
                    {call?.tool}
                  </code>
                </Advanced>
              </summary>
              <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5 px-4 pb-3 font-mono text-xs">
                {args.map(([name, value]) => (
                  <div key={name} className="contents">
                    <dt className="font-sans text-muted-foreground">
                      {humanise(name)}
                    </dt>
                    <dd className="break-words whitespace-pre-wrap">
                      {typeof value === 'string'
                        ? value
                        : JSON.stringify(value, null, 2)}
                    </dd>
                  </div>
                ))}
              </dl>
            </details>
          )}
        </div>
        <DialogFooter className="sm:items-center">
          {expiry && (
            <p className="text-[0.8125rem] text-muted-foreground max-sm:text-center sm:mr-auto">
              {expiry.charAt(0).toUpperCase() + expiry.slice(1)}
            </p>
          )}
          <Button
            variant="secondary"
            disabled={deciding !== undefined}
            onClick={() => decide('deny')}
          >
            {deciding === 'deny' && <Spinner />}
            Deny
          </Button>
          <Button
            variant={destructive ? 'destructive' : 'default'}
            disabled={deciding !== undefined}
            onClick={() => decide('approve')}
          >
            {deciding === 'approve' && <Spinner />}
            {destructive ? verb : 'Allow once'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );

  return {show, dialog};
}
