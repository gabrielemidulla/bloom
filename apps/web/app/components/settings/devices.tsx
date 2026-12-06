import {
  QrCodeIcon,
  RotateCwIcon,
  SmartphoneIcon,
  TimerIcon,
} from 'lucide-react';
import {useEffect, useState} from 'react';

import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  Skeleton,
  Spinner,
  useConfirm,
} from '@bloom/ui';
import {EmptyState, SectionLabel} from '@bloom/ui/page';
import {QrCode} from '~/components/qr-code';
import {QueryView} from '~/components/states';
import {useCreatePairing, useDevices, useRevokeDevice} from '~/data/queries';
import {formatDate, formatRelative} from '~/lib/format';

import {CopyButton, CopyField, IconTile} from './parts';

/** `K7PQM3XW` → `K7PQ-M3XW`, the way people type it. */
export const formatCode = (code: string) =>
  `${code.slice(0, 4)}-${code.slice(4)}`;

function useCountdown(until?: string): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!until) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [until]);
  return until ? Math.max(0, new Date(until).getTime() - now) : 0;
}

function PairDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const pairing = useCreatePairing();
  const {mutate} = pairing;
  const left = useCountdown(pairing.data?.expires_at);
  const expired = pairing.isSuccess && left === 0;

  // A pairing code is single-use, so each opening asks for a new one.
  useEffect(() => {
    if (open) mutate();
  }, [open, mutate]);

  const minutes = Math.floor(left / 60_000);
  const seconds = String(Math.floor((left % 60_000) / 1000)).padStart(2, '0');

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Pair a device</DialogTitle>
          <DialogDescription>
            Scan with your phone’s camera or the Bloom app.
          </DialogDescription>
        </DialogHeader>
        <div className="relative mx-auto flex aspect-square w-full max-w-72 items-center justify-center rounded-2xl border bg-card p-4">
          {pairing.isPending ? (
            <Spinner className="size-5 text-muted-foreground" />
          ) : pairing.data ? (
            <QrCode
              value={pairing.data.url}
              className="size-full motion-enter"
            />
          ) : (
            <p role="alert" className="text-center text-muted-foreground">
              {pairing.error?.message}
            </p>
          )}
          {expired && (
            <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 rounded-2xl bg-card/95 motion-enter">
              <p className="font-medium">This code expired</p>
              <Button size="sm" onClick={() => mutate()}>
                <RotateCwIcon />
                New code
              </Button>
            </div>
          )}
        </div>
        {pairing.data && !expired && (
          <div className="space-y-4 motion-enter">
            <div className="flex items-center justify-between gap-3 rounded-xl bg-muted px-4 py-3">
              <div>
                <p className="text-xs text-muted-foreground">Or type</p>
                <p className="font-mono text-xl font-semibold tracking-[0.12em] select-all">
                  {formatCode(pairing.data.code)}
                </p>
              </div>
              <CopyButton
                value={formatCode(pairing.data.code)}
                what="Code"
                label={null}
              />
            </div>
            <CopyField value={pairing.data.url} what="Link" />
            <p className="flex items-center justify-center gap-1.5 text-caption text-muted-foreground tabular-nums">
              <TimerIcon className="size-3.5" />
              Works once · expires in {minutes}:{seconds}
            </p>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

export function Devices() {
  const devices = useDevices();
  const revoke = useRevokeDevice();
  const confirm = useConfirm();
  const [pairing, setPairing] = useState(false);
  const pairButton = (
    <Button size="sm" onClick={() => setPairing(true)}>
      <QrCodeIcon />
      Pair a device
    </Button>
  );

  async function unpair(id: string, name: string) {
    const confirmed = await confirm({
      title: `Unpair ${name}?`,
      message: 'It’s signed out at once. Pair it again to bring it back.',
      confirmLabel: 'Unpair',
      destructive: true,
    });
    if (confirmed) revoke.mutate(id);
  }

  return (
    <section>
      {/* With none yet, the empty state owns the action. */}
      <SectionLabel
        icon={<SmartphoneIcon />}
        action={devices.data?.length ? pairButton : undefined}
      >
        Your devices
      </SectionLabel>
      <QueryView
        query={devices}
        skeleton={<Skeleton className="h-40 rounded-xl" />}
      >
        {list =>
          list.length === 0 ? (
            <EmptyState
              icon={<SmartphoneIcon />}
              title="No devices yet"
              description="Pair your phone to use Bloom away from the desk."
              action={pairButton}
            />
          ) : (
            <ul className="divide-y border-y">
              {list.map(device => (
                <li
                  key={device.id}
                  className="flex items-center gap-4 py-3.5 motion-enter"
                >
                  <IconTile icon={SmartphoneIcon} />
                  <div className="min-w-0 flex-1">
                    <p className="truncate font-medium">{device.name}</p>
                    <p className="truncate text-caption text-muted-foreground">
                      Paired {formatDate(device.created_at)}
                      {device.last_used_at &&
                        ` · Used ${formatRelative(device.last_used_at)}`}
                    </p>
                  </div>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => unpair(device.id, device.name)}
                  >
                    Unpair
                  </Button>
                </li>
              ))}
            </ul>
          )
        }
      </QueryView>
      <PairDialog open={pairing} onOpenChange={setPairing} />
    </section>
  );
}
