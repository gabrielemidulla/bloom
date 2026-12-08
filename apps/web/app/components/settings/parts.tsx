import {CheckIcon, CopyIcon, XIcon, type LucideIcon} from 'lucide-react';
import {useEffect, useState} from 'react';
import {toast} from 'sonner';

import {
  Button,
  cn,
  copyText as copy,
  Dialog,
  DialogClose,
  DialogPanel,
  Tooltip,
} from '@bloom/ui';

/** Copies text and says so; a browser without clipboard access says that. */
export async function copyText(text: string, what: string): Promise<boolean> {
  try {
    await copy(text);
    toast.success(`${what} copied`);
    return true;
  } catch {
    toast.error(`Couldn’t copy the ${what.toLowerCase()}`, {
      description: 'Select it and copy it yourself.',
    });
    return false;
  }
}

/** A copy button whose icon turns into a check for a moment. */
export function CopyButton({
  value,
  what,
  className,
  label = 'Copy',
}: {
  value: string;
  /** What is copied, for the toast: `Link`. */
  what: string;
  className?: string;
  label?: string | null;
}) {
  const [done, setDone] = useState(false);
  useEffect(() => {
    if (!done) return;
    const timer = setTimeout(() => setDone(false), 1500);
    return () => clearTimeout(timer);
  }, [done]);
  const Icon = done ? CheckIcon : CopyIcon;
  const button = (
    <Button
      variant="secondary"
      size={label ? 'sm' : 'icon-sm'}
      aria-label={label ? undefined : `Copy ${what.toLowerCase()}`}
      className={className}
      onClick={async () => setDone(await copyText(value, what))}
    >
      <Icon className="motion-enter" key={String(done)} />
      {label}
    </Button>
  );
  return label ? button : <Tooltip label="Copy">{button}</Tooltip>;
}

/** Something to copy, in a mono box with its copy button. */
export function CopyField({
  value,
  what,
  className,
}: {
  value: string;
  what: string;
  className?: string;
}) {
  return (
    <div
      className={cn(
        'flex min-w-0 items-center gap-2 rounded-lg border bg-muted/50 py-1 pr-1 pl-3.5',
        className,
      )}
    >
      <code
        aria-label={what}
        className="min-w-0 flex-1 truncate font-mono text-caption select-all"
      >
        {value}
      </code>
      <CopyButton value={value} what={what} label={null} />
    </div>
  );
}

/** An object's icon in a muted tile. */
export function IconTile({
  icon: Icon,
  className,
}: {
  icon: LucideIcon;
  className?: string;
}) {
  return (
    <span
      className={cn(
        'flex size-9 shrink-0 items-center justify-center rounded-md bg-muted text-foreground',
        className,
      )}
    >
      <Icon aria-hidden className="size-4 stroke-[1.75]" />
    </span>
  );
}

/** A dialog that slides in from the right, for detail and set-up. */
export function SidePanel({
  open,
  onOpenChange,
  children,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  children: React.ReactNode;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogPanel className="fixed inset-y-0 right-0 z-50 flex w-full max-w-md flex-col overflow-y-auto border-l bg-popover shadow-lg outline-none data-[state=closed]:motion-exit data-[state=closed]:slide-out-to-right-8 data-[state=open]:motion-enter data-[state=open]:slide-in-from-right-8 sm:my-2 sm:mr-2 sm:rounded-2xl sm:border">
        <DialogClose
          aria-label="Close"
          className="absolute top-5 right-5 flex size-8 items-center justify-center rounded-md text-muted-foreground transition-colors duration-(--duration-fast) ease-out hover:bg-accent hover:text-foreground"
        >
          <XIcon className="size-4" />
        </DialogClose>
        {children}
      </DialogPanel>
    </Dialog>
  );
}
