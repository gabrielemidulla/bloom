import {createContext, useContext, useRef, useState} from 'react';

import {Button} from '~/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '~/components/ui/dialog';

export interface ConfirmOptions {
  title: string;
  message?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  destructive?: boolean;
}

type Confirm = (options: ConfirmOptions) => Promise<boolean>;

const ConfirmContext = createContext<Confirm | null>(null);

/** One confirmation dialog for the whole app, asked for with a promise. */
export function ConfirmProvider({children}: {children: React.ReactNode}) {
  const [options, setOptions] = useState<ConfirmOptions>({title: ''});
  const [open, setOpen] = useState(false);
  const resolver = useRef<(confirmed: boolean) => void>(undefined);

  const confirm: Confirm = next =>
    new Promise(resolve => {
      resolver.current?.(false);
      resolver.current = resolve;
      setOptions(next);
      setOpen(true);
    });

  function answer(confirmed: boolean) {
    resolver.current?.(confirmed);
    resolver.current = undefined;
    setOpen(false);
  }

  return (
    <ConfirmContext value={confirm}>
      {children}
      <Dialog open={open} onOpenChange={next => !next && answer(false)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>{options.title}</DialogTitle>
            {options.message && (
              <DialogDescription>{options.message}</DialogDescription>
            )}
          </DialogHeader>
          <DialogFooter>
            <Button variant="secondary" onClick={() => answer(false)}>
              {options.cancelLabel ?? 'Cancel'}
            </Button>
            <Button
              variant={options.destructive ? 'destructive' : 'default'}
              onClick={() => answer(true)}
            >
              {options.confirmLabel ?? 'Confirm'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </ConfirmContext>
  );
}

export function useConfirm(): Confirm {
  const confirm = useContext(ConfirmContext);
  if (!confirm) throw new Error('useConfirm needs a ConfirmProvider.');
  return confirm;
}
