import {ErrorState} from '@bloom/ui/page';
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

export {QueryView};
