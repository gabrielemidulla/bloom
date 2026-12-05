import {MoreHorizontalIcon, UserMinusIcon, UsersIcon} from 'lucide-react';

import {
  Avatar,
  Button,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  Skeleton,
  useConfirm,
} from '@bloom/ui';
import {ErrorState} from '@bloom/ui/page';
import {
  useCurrentUser,
  useDeleteUser,
  useUpdateUser,
  useUserRoles,
  useUsers,
} from '~/data/queries';
import type {User, UserRole} from '~/data/types';
import {formatDate} from '~/lib/format';

import {RoleSelect} from './roles';

function PersonRow({user, roles}: {user: User; roles: UserRole[]}) {
  const me = useCurrentUser();
  const update = useUpdateUser();
  const remove = useDeleteUser();
  const confirm = useConfirm();
  const self = user.id === me.id;

  async function onRemove() {
    const confirmed = await confirm({
      title: `Remove ${user.name}?`,
      message:
        'They’re signed out everywhere and their devices are unpaired. What they made in modules stays.',
      confirmLabel: 'Remove',
      destructive: true,
    });
    if (confirmed) remove.mutate(user.id);
  }

  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-3 py-3.5 motion-enter">
      <Avatar name={user.name} className="size-9" />
      <div className="min-w-0 flex-1 basis-40">
        <p className="truncate font-medium">
          {user.name}
          {self && (
            <span className="ml-2 font-normal text-muted-foreground">You</span>
          )}
        </p>
        <p className="truncate text-[0.8125rem] text-muted-foreground">
          {user.email}
        </p>
      </div>
      <p className="hidden text-[0.8125rem] text-muted-foreground whitespace-nowrap lg:block">
        Joined {formatDate(user.created_at)}
      </p>
      <div className="flex items-center gap-1 max-sm:w-full max-sm:pl-13">
        <RoleSelect
          roles={roles}
          value={user.role_id}
          disabled={self || update.isPending}
          onChange={roleId => update.mutate({id: user.id, roleId})}
          label={`${user.name}’s role`}
          className="h-9 w-40 max-sm:flex-1"
        />
        <DropdownMenu>
          <DropdownMenuTrigger asChild disabled={self}>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={`More for ${user.name}`}
              className="text-muted-foreground"
            >
              <MoreHorizontalIcon />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem variant="destructive" onSelect={onRemove}>
              <UserMinusIcon />
              Remove from Bloom
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </li>
  );
}

export function PeopleList() {
  const users = useUsers();
  const roles = useUserRoles();
  if (users.isError || roles.isError) {
    return (
      <ErrorState
        error={(users.error ?? roles.error) as Error}
        onRetry={() => {
          void users.refetch();
          void roles.refetch();
        }}
      />
    );
  }
  if (!users.data || !roles.data) {
    return (
      <ul className="divide-y border-y">
        {[0, 1, 2, 3].map(i => (
          <li key={i} className="flex items-center gap-4 py-3.5">
            <Skeleton className="size-9 rounded-full" />
            <Skeleton className="h-9 flex-1" />
          </li>
        ))}
      </ul>
    );
  }
  return (
    <section aria-label="People">
      <p className="mb-2 flex items-center gap-2 text-xs font-medium text-muted-foreground">
        <UsersIcon className="size-3.5" />
        {users.data.length} {users.data.length === 1 ? 'person' : 'people'}
      </p>
      <ul className="divide-y border-y">
        {users.data.map(user => (
          <PersonRow key={user.id} user={user} roles={roles.data} />
        ))}
      </ul>
    </section>
  );
}
