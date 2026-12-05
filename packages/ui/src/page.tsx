/**
 * The parts of a page, shared by the dashboard and module UIs so a module
 * reads as part of Bloom: one header, sections, quiet empty and error
 * states, and the list-and-detail layout.
 */

import {CircleAlertIcon, RotateCwIcon} from 'lucide-react';

import {cn} from './cn';
import {Button} from './components/button';

/** A scrolling page with Bloom's width and padding. */
function Page({className, ...props}: React.ComponentProps<'main'>) {
  return <main className={cn('page', className)} {...props} />;
}

/** The in-page header: what this view is, and its one clear action. */
function PageHeader({
  title,
  description,
  action,
}: {
  title: string;
  description?: string;
  action?: React.ReactNode;
}) {
  return (
    <header className="mb-10 flex flex-wrap items-end justify-between gap-x-8 gap-y-5">
      <div className="space-y-2">
        <h1 className="text-[1.75rem] leading-tight font-semibold tracking-tight">
          {title}
        </h1>
        {description && (
          <p className="max-w-prose text-[0.9375rem] text-muted-foreground">
            {description}
          </p>
        )}
      </div>
      {action}
    </header>
  );
}

function SectionTitle({
  title,
  description,
  action,
  className,
}: {
  title: string;
  description?: string;
  action?: React.ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        'mb-5 flex flex-wrap items-end justify-between gap-x-6 gap-y-3',
        className,
      )}
    >
      <div className="space-y-1">
        <h2 className="text-base font-semibold tracking-tight">{title}</h2>
        {description && <p className="text-muted-foreground">{description}</p>}
      </div>
      {action}
    </div>
  );
}

/** A titled part of a page. */
function PageSection({
  title,
  description,
  action,
  className,
  children,
}: {
  title: string;
  description?: string;
  action?: React.ReactNode;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <section className={cn('mb-(--space-section)', className)}>
      <SectionTitle title={title} description={description} action={action} />
      {children}
    </section>
  );
}

/** A row of actions, such as the buttons above a list. */
function Toolbar({className, ...props}: React.ComponentProps<'div'>) {
  return (
    <div
      role="toolbar"
      className={cn('flex flex-wrap items-center gap-2', className)}
      {...props}
    />
  );
}

/**
 * A section's label: small, quiet, with its icon. No sentence under it;
 * what follows says the rest.
 */
function SectionLabel({
  icon,
  action,
  className,
  children,
}: {
  /** A lucide icon. */
  icon?: React.ReactNode;
  action?: React.ReactNode;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <div
      className={cn(
        'mb-3 flex min-h-8 items-center justify-between gap-4',
        className,
      )}
    >
      <h2 className="flex items-center gap-2 text-xs font-medium text-muted-foreground [&_svg]:size-3.5 [&_svg]:shrink-0">
        {icon}
        {children}
      </h2>
      {action}
    </div>
  );
}

/** Nothing here yet: an icon, a title, one line and one button. */
function EmptyState({
  icon,
  title,
  description,
  action,
  className,
}: {
  /** A lucide icon, shown above the title. */
  icon?: React.ReactNode;
  title: string;
  description?: string;
  action?: React.ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        'flex flex-col items-center px-6 py-14 text-center motion-enter',
        className,
      )}
    >
      {icon && (
        <span className="mb-4 flex size-10 items-center justify-center rounded-md bg-muted text-muted-foreground [&>svg]:size-5">
          {icon}
        </span>
      )}
      <h3 className="font-medium">{title}</h3>
      {description && (
        <p className="mt-1 max-w-sm text-balance text-muted-foreground">
          {description}
        </p>
      )}
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}

/** What failed to load, said inline, with a way to try again. */
function ErrorState({
  error,
  title,
  onRetry,
  className,
}: {
  error: Error;
  /** What failed, when the page can say it better than the error. */
  title?: string;
  onRetry?: () => void;
  className?: string;
}) {
  return (
    <div
      role="alert"
      className={cn(
        'flex flex-wrap items-center gap-x-4 gap-y-3 rounded-xl bg-muted/60 px-4 py-3.5 motion-enter',
        className,
      )}
    >
      <CircleAlertIcon className="size-4 shrink-0 text-destructive" />
      <div className="min-w-0 flex-1 basis-56">
        <p className="font-medium">
          {title ??
            (error.name === 'ApiError'
              ? 'That didn’t load'
              : 'Something broke')}
        </p>
        <p className="break-words text-muted-foreground">{error.message}</p>
      </div>
      {onRetry && (
        <Button variant="secondary" size="sm" onClick={onRetry}>
          <RotateCwIcon />
          Try again
        </Button>
      )}
    </div>
  );
}

/**
 * Says what went wrong in a sentence, how to fix it in another, and offers
 * the buttons that do (`children`).
 */
function Notice({
  icon,
  title,
  description,
  className,
  children,
}: {
  /** A 16 px glyph before the title. */
  icon?: React.ReactNode;
  title: string;
  description?: string;
  className?: string;
  children?: React.ReactNode;
}) {
  return (
    <div
      role="alert"
      className={cn(
        'rounded-xl border bg-card px-5 py-4 shadow-xs motion-enter',
        className,
      )}
    >
      <p className="flex items-center gap-2 font-medium [&_svg]:size-4 [&_svg]:shrink-0">
        {icon}
        {title}
      </p>
      {description && (
        <p className="mt-1 text-muted-foreground">{description}</p>
      )}
      {children && <div className="mt-4 flex flex-wrap gap-2">{children}</div>}
    </div>
  );
}

/**
 * A list beside the item it opened, filling the frame: conversations and a
 * thread, notes and a note. On a phone only one shows; `showAside` says
 * which.
 */
function SplitView({
  aside,
  asideLabel,
  showAside,
  className,
  children,
}: {
  aside: React.ReactNode;
  /** Names the list for screen readers, e.g. `Conversations`. */
  asideLabel: string;
  showAside: boolean;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <div
      className={cn(
        'grid h-dvh grid-cols-1 md:grid-cols-[20rem_minmax(0,1fr)]',
        className,
      )}
    >
      <aside
        aria-label={asideLabel}
        className={cn(
          'min-h-0 flex-col overflow-y-auto md:flex md:border-r',
          showAside ? 'flex' : 'hidden',
        )}
      >
        {aside}
      </aside>
      <div
        className={cn(
          'min-h-0 min-w-0 flex-col md:flex',
          showAside ? 'hidden' : 'flex',
        )}
      >
        {children}
      </div>
    </div>
  );
}

export {
  EmptyState,
  ErrorState,
  Notice,
  Page,
  PageHeader,
  PageSection,
  SectionLabel,
  SectionTitle,
  SplitView,
  Toolbar,
};
