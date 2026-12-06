import {
  CheckIcon,
  ClockIcon,
  CopyIcon,
  LinkIcon,
  MailIcon,
  UserPlusIcon,
  XIcon,
} from 'lucide-react';
import {useState} from 'react';

import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Field,
  Input,
  Skeleton,
  SubmitButton,
  Tooltip,
} from '@bloom/ui';
import {EmptyState} from '@bloom/ui/page';
import {copyText, IconTile} from '~/components/settings/parts';
import {QueryView} from '~/components/states';
import {
  useCreateInvitation,
  useDeleteInvitation,
  useInvitations,
  useUserRoles,
} from '~/data/queries';
import type {CreatedInvitation} from '~/data/types';
import {formatRelative} from '~/lib/format';

import {roleLabel, RoleSelect} from './roles';

export function InviteDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const create = useCreateInvitation();
  const roles = useUserRoles().data ?? [];
  const member = roles.find(role => role.builtin && role.name === 'member');
  const [roleId, setRoleId] = useState<string>();
  const [created, setCreated] = useState<CreatedInvitation>();
  const chosen = roleId ?? member?.id;
  const link =
    created && (created.url ?? `${location.origin}/invite/${created.token}`);

  function change(next: boolean) {
    onOpenChange(next);
    if (!next) {
      setCreated(undefined);
      setRoleId(undefined);
      create.reset();
    }
  }

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const note = String(new FormData(event.currentTarget).get('note'));
    create.mutate(
      {note: note.trim(), role_id: chosen},
      {onSuccess: setCreated},
    );
  }

  return (
    <Dialog open={open} onOpenChange={change}>
      <DialogContent className="max-w-md">
        {created && link ? (
          <div className="flex flex-col gap-6 motion-enter">
            <span className="flex size-11 items-center justify-center rounded-full bg-foreground text-background">
              <CheckIcon className="size-5" />
            </span>
            <DialogHeader>
              <DialogTitle>Invitation ready</DialogTitle>
              <DialogDescription>
                Send it yourself. It works once, expires{' '}
                {formatRelative(created.invitation.expires_at)}, and won’t be
                shown again.
              </DialogDescription>
            </DialogHeader>
            {/* Copy link below copies it; here it can be read or picked. */}
            <Input
              readOnly
              value={link}
              aria-label="Link"
              className="font-mono text-caption"
              onFocus={event => event.currentTarget.select()}
            />
            <DialogFooter>
              <Button variant="secondary" onClick={() => change(false)}>
                Done
              </Button>
              <Button onClick={() => void copyText(link, 'Link')}>
                <CopyIcon />
                Copy link
              </Button>
            </DialogFooter>
          </div>
        ) : (
          <form onSubmit={submit} className="flex flex-col gap-6">
            <DialogHeader>
              <DialogTitle>Invite someone</DialogTitle>
              <DialogDescription>
                You get a single-use link to send. Bloom sends no email.
              </DialogDescription>
            </DialogHeader>
            <Field label="Who it’s for" hint="Optional. They see it too.">
              {id => (
                <Input
                  id={id}
                  name="note"
                  placeholder="Noor"
                  maxLength={200}
                  autoComplete="off"
                  autoFocus
                />
              )}
            </Field>
            <Field label="Role">
              {() =>
                chosen ? (
                  <RoleSelect
                    roles={roles}
                    value={chosen}
                    onChange={setRoleId}
                  />
                ) : (
                  <Skeleton className="h-10" />
                )
              }
            </Field>
            <DialogFooter>
              <SubmitButton pending={create.isPending}>
                <LinkIcon />
                Create link
              </SubmitButton>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

export function InvitationList({onInvite}: {onInvite: () => void}) {
  const invitations = useInvitations();
  const roles = useUserRoles().data ?? [];
  const revoke = useDeleteInvitation();
  return (
    <QueryView
      query={invitations}
      skeleton={<Skeleton className="h-40 rounded-xl" />}
    >
      {list =>
        list.length === 0 ? (
          <EmptyState
            icon={<MailIcon />}
            title="No open invitations"
            description="An invitation link is the only way in."
            action={
              <Button onClick={onInvite}>
                <UserPlusIcon />
                Invite
              </Button>
            }
          />
        ) : (
          <>
            <p className="mb-2 flex items-center gap-2 text-xs font-medium text-muted-foreground">
              <MailIcon className="size-3.5" />
              {list.length} open, each works once
            </p>
            <ul className="divide-y border-y">
              {list.map(invitation => {
                const role = roles.find(r => r.id === invitation.role_id);
                return (
                  <li
                    key={invitation.id}
                    className="flex items-center gap-4 py-3.5 motion-enter"
                  >
                    <IconTile icon={MailIcon} />
                    <div className="min-w-0 flex-1">
                      <p className="truncate font-medium">
                        {invitation.note || 'Anyone with the link'}
                      </p>
                      <p className="flex items-center gap-1.5 truncate text-caption text-muted-foreground">
                        {role ? roleLabel(role) : invitation.role}
                        <span aria-hidden>·</span>
                        <ClockIcon className="size-3.5 shrink-0" />
                        Expires {formatRelative(invitation.expires_at)}
                      </p>
                    </div>
                    <Tooltip label="Revoke">
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label={`Revoke the invitation ${invitation.note}`}
                        className="text-muted-foreground"
                        onClick={() => revoke.mutate(invitation.id)}
                      >
                        <XIcon />
                      </Button>
                    </Tooltip>
                  </li>
                );
              })}
            </ul>
          </>
        )
      }
    </QueryView>
  );
}
