import type {UseQueryResult} from '@tanstack/react-query';
import {RotateCwIcon} from 'lucide-react';

import {Petals} from '~/components/petals';
import {Button} from '~/components/ui/button';
import {cn} from '~/lib/utils';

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

function EmptyState({
  title,
  description,
  action,
  className,
}: {
  title: string;
  description: string;
  action?: React.ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        'relative flex flex-col items-center overflow-hidden rounded-xl border border-dashed px-6 py-16 text-center',
        className,
      )}
    >
      <Petals className="absolute top-1/2 left-1/2 size-[34rem] -translate-1/2 opacity-[0.07]" />
      <h3 className="relative font-medium">{title}</h3>
      <p className="relative mt-1.5 max-w-sm text-balance text-muted-foreground">
        {description}
      </p>
      {action && <div className="relative mt-6">{action}</div>}
    </div>
  );
}

function ErrorState({
  error,
  onRetry,
  className,
}: {
  error: Error;
  onRetry?: () => void;
  className?: string;
}) {
  return (
    <div
      role="alert"
      className={cn(
        'flex flex-col items-center rounded-xl border px-6 py-16 text-center',
        className,
      )}
    >
      <span className="mb-4 size-2 rounded-full bg-destructive" />
      <h3 className="font-medium">
        {error.name === 'ApiError' ? 'That didn’t load' : 'Something broke'}
      </h3>
      <p className="mt-1.5 max-w-sm text-balance text-muted-foreground">
        {error.message}
      </p>
      {onRetry && (
        <Button variant="secondary" className="mt-6" onClick={onRetry}>
          <RotateCwIcon />
          Try again
        </Button>
      )}
    </div>
  );
}

/** Renders a query's three states so no screen forgets one. */
function QueryView<T>({
  query,
  skeleton,
  children,
}: {
  query: UseQueryResult<T, Error>;
  skeleton: React.ReactNode;
  children: (data: T) => React.ReactNode;
}) {
  if (query.isPending) return skeleton;
  if (query.isError) {
    return <ErrorState error={query.error} onRetry={() => query.refetch()} />;
  }
  return children(query.data);
}

export {EmptyState, ErrorState, PageHeader, QueryView, SectionTitle};
