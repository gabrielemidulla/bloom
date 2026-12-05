import {
  ArrowUpRightIcon,
  CircleAlertIcon,
  KeyboardIcon,
  SmartphoneIcon,
} from 'lucide-react';
import {useSearchParams} from 'react-router';

import {Button} from '@bloom/ui';
import {BloomIcon, BloomWordmark} from '~/components/brand';
import {formatCode} from '~/components/settings/devices';
import {CopyButton, CopyField} from '~/components/settings/parts';

/**
 * Where a pairing link lands when it opens in a browser rather than the
 * app: it hands the link to the app, or shows what to type instead. It
 * needs no sign-in; the code is the secret, and it works once.
 */
export default function Pair() {
  const [params] = useSearchParams();
  const code = (params.get('code') ?? '')
    .replace(/[^a-z0-9]/gi, '')
    .toUpperCase();
  const address = location.origin;
  const app = `bloom://pair?url=${encodeURIComponent(address)}&code=${code}`;

  return (
    <div className="flex min-h-dvh flex-col items-center justify-center bg-frame px-(--space-page) py-12">
      <title>Pair the Bloom app · Bloom</title>
      <div className="flex w-full max-w-sm flex-col gap-8">
        <div className="flex items-center justify-center gap-3">
          <BloomIcon className="size-7" />
          <BloomWordmark className="h-4" />
        </div>
        <main className="flex flex-col gap-6 rounded-2xl border bg-background p-7 shadow-sm motion-enter">
          <span className="flex size-11 items-center justify-center rounded-xl bg-muted">
            <SmartphoneIcon className="size-5 stroke-[1.75]" />
          </span>
          {code.length === 8 ? (
            <>
              <div className="space-y-1.5">
                <h1 className="text-xl font-semibold tracking-tight">
                  Pair the Bloom app
                </h1>
                <p className="text-muted-foreground">
                  This link signs the app on your phone in to this Bloom.
                </p>
              </div>
              <Button asChild size="lg" className="w-full">
                <a href={app}>
                  Open in the Bloom app
                  <ArrowUpRightIcon />
                </a>
              </Button>
              <div className="space-y-3 border-t pt-6">
                <p className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
                  <KeyboardIcon className="size-3.5" />
                  Or type these in the app
                </p>
                <div className="flex items-center justify-between gap-3 rounded-xl bg-muted px-4 py-3">
                  <span className="font-mono text-2xl font-semibold tracking-[0.12em] select-all">
                    {formatCode(code)}
                  </span>
                  <CopyButton
                    value={formatCode(code)}
                    what="Code"
                    label={null}
                  />
                </div>
                <CopyField value={address} what="Address" />
                <p className="text-[0.8125rem] text-muted-foreground">
                  The code works once, for ten minutes.
                </p>
              </div>
            </>
          ) : (
            <div className="space-y-1.5">
              <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
                <CircleAlertIcon className="size-5 text-destructive" />
                This link has no code
              </h1>
              <p className="text-muted-foreground">
                Make a new one in Bloom, under Settings, Devices, Pair a device.
              </p>
            </div>
          )}
        </main>
        <p className="text-center text-[0.8125rem] text-muted-foreground">
          Your models, your data, your hardware.
        </p>
      </div>
    </div>
  );
}
