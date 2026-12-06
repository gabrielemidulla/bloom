import {useCrumbs} from '~/components/shell/crumbs';
import {NotFound} from '~/components/states';

/** Any address the dashboard does not know, in the shell. */
export default function NotFoundPage() {
  useCrumbs({label: 'Not found'});
  return <NotFound />;
}
