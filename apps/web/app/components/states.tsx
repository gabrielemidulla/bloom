import {CompassIcon} from 'lucide-react';
import {Link} from 'react-router';

import {Button} from '@bloom/ui';
import {EmptyState, ErrorState} from '@bloom/ui/page';
import type {UseQueryResult} from '@tanstack/react-query';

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

/**
 * Nothing at this address, inside the shell: says so, and offers the one
 * place worth going instead. Trying again would not help.
 */
function NotFound({
  title = 'Page not found',
  description = 'Nothing lives at this address. It may have moved.',
  to = '/',
  action = 'Go home',
}: {
  title?: string;
  description?: string;
  to?: string;
  action?: string;
}) {
  return (
    <div className="flex flex-1 items-center justify-center p-(--space-page)">
      <EmptyState
        icon={<CompassIcon />}
        title={title}
        description={description}
        action={
          <Button asChild variant="secondary">
            <Link to={to} viewTransition>
              {action}
            </Link>
          </Button>
        }
      />
    </div>
  );
}

/** A module's address, for a module this Bloom doesn't have. */
function NotInstalled() {
  return (
    <NotFound
      title="This module isn’t installed"
      description="It may have been uninstalled, or the link has a typo."
      to="/modules"
      action="Go to Modules"
    />
  );
}

export {NotFound, NotInstalled, QueryView};
