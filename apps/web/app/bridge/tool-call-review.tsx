import {EyeIcon, PencilIcon, TriangleAlertIcon} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';
import {type ToolCallDecision} from '@bloom/ui/protocol';
import {
  Badge,
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Spinner,
} from '@bloom/ui';

import {BridgeRefusal} from '~/bridge/audio-recorder';
import {approveToolCall, denyToolCall, getToolCall} from '~/data/queries';
import type {ApiError} from '~/data/types';

type ToolCall = Awaited<ReturnType<typeof getToolCall>>;

const RISK = {
  read: {icon: EyeIcon, label: 'Reads'},
  write: {icon: PencilIcon, label: 'Changes'},
  destructive: {icon: TriangleAlertIcon, label: 'Deletes'},
};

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

  const call = review?.call;
  const risk = RISK[call?.risk ?? 'read'];
  const args = Object.entries(call?.args ?? {});
  const dialog = (
    <Dialog
      open={review !== undefined}
      onOpenChange={open => !open && !deciding && cancel()}
    >
      <DialogContent
        className="max-w-md gap-6 outline-none"
        // Focus the dialog itself: a ring on a button reads as a choice made.
        onOpenAutoFocus={event => {
          event.preventDefault();
          (event.currentTarget as HTMLElement).focus();
        }}
      >
        <DialogHeader>
          <DialogTitle>{call?.title}</DialogTitle>
          <DialogDescription>
            {moduleName} asks to do this as you. {call?.description}
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-3">
          <Badge
            variant={call?.risk === 'destructive' ? 'destructive' : 'secondary'}
            className="self-start"
          >
            <risk.icon />
            {risk.label}
          </Badge>
          {args.length > 0 && (
            <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5 rounded-lg bg-muted px-4 py-3 font-mono text-xs">
              {args.map(([name, value]) => (
                <div key={name} className="contents">
                  <dt className="text-muted-foreground">{name}</dt>
                  <dd className="break-words whitespace-pre-wrap">
                    {typeof value === 'string'
                      ? value
                      : JSON.stringify(value, null, 2)}
                  </dd>
                </div>
              ))}
            </dl>
          )}
        </div>
        <DialogFooter>
          <Button
            variant="secondary"
            disabled={deciding !== undefined}
            onClick={() => decide('deny')}
          >
            {deciding === 'deny' && <Spinner />}
            Deny
          </Button>
          <Button
            variant={call?.risk === 'destructive' ? 'destructive' : 'default'}
            disabled={deciding !== undefined}
            onClick={() => decide('approve')}
          >
            {deciding === 'approve' && <Spinner />}
            Approve
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );

  return {show, dialog};
}
