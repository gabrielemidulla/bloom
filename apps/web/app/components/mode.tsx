import {SlidersHorizontalIcon} from 'lucide-react';
import {Link} from 'react-router';
import {toast} from 'sonner';

import {Button} from '@bloom/ui';
import {EmptyState} from '@bloom/ui/page';
import {useCurrentUser, useUpdateMode} from '~/data/queries';

/** Where this browser remembers that a person has met Advanced. */
const welcomedKey = (userId: string) => `bloom.advanced.welcomed.${userId}`;

/**
 * Turns Advanced on or off for the signed-in person, from wherever they
 * asked: Settings, the user menu or the palette. The first time it comes
 * on, a toast says what it adds.
 */
export function useSwitchMode() {
  const user = useCurrentUser();
  const update = useUpdateMode();
  return {
    pending: update.isPending,
    switchTo(advanced: boolean, onSaved?: () => void) {
      update.mutate(advanced ? 'advanced' : 'simple', {
        onSuccess: () => {
          onSaved?.();
          if (!advanced || localStorage.getItem(welcomedKey(user.id))) return;
          localStorage.setItem(welcomedKey(user.id), 'true');
          toast('Advanced is on', {
            description:
              'Model choice, parameters and the fine print. For the nerd in you.',
            duration: 6000,
          });
        },
        onError: () => toast.error('Couldn’t change the mode. Try again.'),
      });
    },
  };
}

/**
 * Shown in Simple in place of a page that exists in Advanced only, as
 * `<Advanced fallback={<PartOfAdvanced />}>`. Not a 404: people share
 * links, and the page is one switch away.
 */
export function PartOfAdvanced() {
  const {pending, switchTo} = useSwitchMode();
  return (
    <div className="flex flex-1 items-center justify-center p-(--space-page)">
      <EmptyState
        icon={<SlidersHorizontalIcon />}
        title="This is part of Advanced"
        action={
          <div className="flex flex-wrap justify-center gap-2">
            <Button disabled={pending} onClick={() => switchTo(true)}>
              Turn on Advanced
            </Button>
            <Button asChild variant="ghost">
              <Link to="/" viewTransition>
                Go home
              </Link>
            </Button>
          </div>
        }
      />
    </div>
  );
}
