import {XIcon} from 'lucide-react';
import {Dialog as DialogPrimitive} from 'radix-ui';

import {cn} from '../cn';

const Dialog = DialogPrimitive.Root;
const DialogTrigger = DialogPrimitive.Trigger;
const DialogClose = DialogPrimitive.Close;

// Below the content it dims, whatever the DOM order: Radix portals the
// overlay and the content separately, so a dialog opened again while it is
// still closing appends a new overlay after the content still on screen.
function DialogOverlay() {
  return (
    <DialogPrimitive.Overlay className="fixed inset-0 z-40 bg-overlay data-[state=closed]:motion-exit data-[state=open]:motion-enter" />
  );
}

/** A centred dialog; on a phone it sits at the bottom edge like a sheet. */
function DialogContent({
  className,
  children,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Content>) {
  return (
    <DialogPrimitive.Portal>
      <DialogOverlay />
      <DialogPrimitive.Content
        className={cn(
          'fixed top-auto bottom-0 left-1/2 z-50 flex max-h-[92dvh] w-full max-w-lg -translate-x-1/2 flex-col gap-6 overflow-y-auto rounded-t-2xl border bg-popover p-6 shadow-lg sm:top-1/2 sm:bottom-auto sm:-translate-y-1/2 sm:rounded-2xl sm:p-8',
          'data-[state=closed]:motion-exit data-[state=open]:motion-enter max-sm:data-[state=open]:slide-in-from-bottom-4 sm:data-[state=closed]:zoom-out-[0.98] sm:data-[state=open]:zoom-in-[0.98]',
          className,
        )}
        {...props}
      >
        {children}
        <DialogPrimitive.Close
          aria-label="Close"
          className="absolute top-5 right-5 flex size-8 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
        >
          <XIcon className="size-4" />
        </DialogPrimitive.Close>
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  );
}

/**
 * A dialog that places and styles itself entirely through `className`, for
 * dialogs shaped like nothing else, such as a command palette.
 */
function DialogPanel(
  props: React.ComponentProps<typeof DialogPrimitive.Content>,
) {
  return (
    <DialogPrimitive.Portal>
      <DialogOverlay />
      <DialogPrimitive.Content {...props} />
    </DialogPrimitive.Portal>
  );
}

/** A panel that slides in from the left: the sidebar on a phone. */
function SheetContent({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Content>) {
  return (
    <DialogPrimitive.Portal>
      <DialogOverlay />
      <DialogPrimitive.Content
        className={cn(
          'fixed inset-y-0 left-0 z-50 w-72 max-w-[85vw] bg-frame shadow-lg data-[state=closed]:motion-exit data-[state=closed]:slide-out-to-left-8 data-[state=open]:motion-enter data-[state=open]:slide-in-from-left-8',
          className,
        )}
        {...props}
      />
    </DialogPrimitive.Portal>
  );
}

function DialogHeader({className, ...props}: React.ComponentProps<'div'>) {
  return (
    <div className={cn('flex flex-col gap-2 pr-8', className)} {...props} />
  );
}

function DialogFooter({className, ...props}: React.ComponentProps<'div'>) {
  return (
    <div
      className={cn(
        'flex flex-col-reverse gap-2 sm:flex-row sm:justify-end',
        className,
      )}
      {...props}
    />
  );
}

function DialogTitle({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Title>) {
  return (
    <DialogPrimitive.Title
      className={cn('text-lg font-semibold tracking-tight', className)}
      {...props}
    />
  );
}

function DialogDescription({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Description>) {
  return (
    <DialogPrimitive.Description
      className={cn('text-muted-foreground', className)}
      {...props}
    />
  );
}

export {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogPanel,
  DialogTitle,
  DialogTrigger,
  SheetContent,
};
