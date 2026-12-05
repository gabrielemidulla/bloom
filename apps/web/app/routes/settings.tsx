import {CopyIcon, PlusIcon, SmartphoneIcon, Trash2Icon} from 'lucide-react';
import {useState} from 'react';
import {useSearchParams} from 'react-router';
import {toast} from 'sonner';

import {useConfirm} from '~/components/confirm';
import {
  Field,
  FormError,
  PasswordInput,
  Spinner,
  SubmitButton,
} from '~/components/form';
import {QrCode} from '~/components/qr-code';
import {useCrumbs} from '~/components/shell/crumbs';
import {
  EmptyState,
  PageHeader,
  QueryView,
  SectionTitle,
} from '~/components/states';
import {Avatar} from '~/components/ui/avatar';
import {Badge} from '~/components/ui/badge';
import {Button} from '~/components/ui/button';
import {Card} from '~/components/ui/card';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '~/components/ui/dialog';
import {Input} from '~/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '~/components/ui/select';
import {Skeleton} from '~/components/ui/skeleton';
import {Tabs, TabsContent, TabsList, TabsTrigger} from '~/components/ui/tabs';
import {Tooltip} from '~/components/ui/tooltip';
import {
  useChangePassword,
  useCreateInvitation,
  useCreatePairing,
  useCurrentUser,
  useDeleteInvitation,
  useDeleteUser,
  useDevices,
  useInvitations,
  useRevokeDevice,
  useSystemInfo,
  useUpdateMe,
  useUpdateUser,
  useUsers,
} from '~/data/queries';
import type {CreatedInvitation, Role, User} from '~/data/types';
import {formatDate, formatRelative} from '~/lib/format';

const listSkeleton = <Skeleton className="h-44 rounded-xl" />;

async function copy(text: string, what: string) {
  await navigator.clipboard.writeText(text);
  toast.success(`${what} copied`);
}

function RoleSelect({
  value,
  onChange,
  disabled,
  className,
}: {
  value: Role;
  onChange: (role: Role) => void;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <Select value={value} onValueChange={onChange} disabled={disabled}>
      <SelectTrigger className={className} aria-label="Role">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="member">Member</SelectItem>
        <SelectItem value="admin">Admin</SelectItem>
      </SelectContent>
    </Select>
  );
}

// --- Profile ----------------------------------------------------------------

function ProfileTab() {
  const user = useCurrentUser();
  const update = useUpdateMe();
  const password = useChangePassword();

  function saveProfile(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    update.mutate(
      {name: String(form.get('name')), email: String(form.get('email'))},
      {onSuccess: () => toast.success('Profile saved')},
    );
  }

  function savePassword(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const element = event.currentTarget;
    const form = new FormData(element);
    password.mutate(
      {
        current_password: String(form.get('current')),
        new_password: String(form.get('new')),
      },
      {
        onSuccess: () => {
          element.reset();
          toast.success('Password changed');
        },
      },
    );
  }

  return (
    <div className="max-w-2xl space-y-(--space-section)">
      <section>
        <SectionTitle
          title="Profile"
          description="How you appear to others on this Bloom."
        />
        <Card>
          <form onSubmit={saveProfile} className="flex flex-col gap-6">
            <Field label="Name">
              {id => (
                <Input
                  id={id}
                  name="name"
                  autoComplete="name"
                  defaultValue={user.name}
                  required
                />
              )}
            </Field>
            <Field label="Email">
              {id => (
                <Input
                  id={id}
                  name="email"
                  type="email"
                  autoComplete="username"
                  defaultValue={user.email}
                  required
                />
              )}
            </Field>
            <SubmitButton pending={update.isPending} className="self-start">
              Save profile
            </SubmitButton>
          </form>
        </Card>
      </section>
      <section>
        <SectionTitle
          title="Password"
          description="Changing it signs out your other browsers."
        />
        <Card>
          <form onSubmit={savePassword} className="flex flex-col gap-6">
            <Field label="Current password">
              {id => (
                <PasswordInput
                  id={id}
                  name="current"
                  autoComplete="current-password"
                  required
                />
              )}
            </Field>
            <Field label="New password" hint="At least 8 characters.">
              {id => (
                <PasswordInput
                  id={id}
                  name="new"
                  autoComplete="new-password"
                  minLength={8}
                  required
                />
              )}
            </Field>
            <FormError error={password.error} />
            <SubmitButton pending={password.isPending} className="self-start">
              Change password
            </SubmitButton>
          </form>
        </Card>
      </section>
    </div>
  );
}

// --- Users and invitations --------------------------------------------------

function UserRow({user}: {user: User}) {
  const me = useCurrentUser();
  const update = useUpdateUser();
  const remove = useDeleteUser();
  const confirm = useConfirm();
  const self = user.id === me.id;

  async function onRemove() {
    const confirmed = await confirm({
      title: `Remove ${user.name}?`,
      message:
        'They are signed out everywhere and their devices are unpaired. What they made inside modules stays.',
      confirmLabel: 'Remove',
      destructive: true,
    });
    if (confirmed) remove.mutate(user.id);
  }

  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-3 px-(--space-card) py-4">
      <Avatar name={user.name} className="size-9" />
      <div className="min-w-0 flex-1 basis-48">
        <p className="truncate font-medium">
          {user.name}
          {self && (
            <span className="ml-2 font-normal text-muted-foreground">You</span>
          )}
        </p>
        <p className="truncate text-muted-foreground">{user.email}</p>
      </div>
      <RoleSelect
        value={user.role}
        disabled={self || update.isPending}
        onChange={role => update.mutate({id: user.id, role})}
        className="w-32"
      />
      <Tooltip label={self ? undefined : 'Remove'}>
        <Button
          variant="ghost"
          size="icon"
          aria-label={`Remove ${user.name}`}
          disabled={self}
          onClick={onRemove}
          className="text-muted-foreground"
        >
          <Trash2Icon />
        </Button>
      </Tooltip>
    </li>
  );
}

function InviteDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const create = useCreateInvitation();
  const [role, setRole] = useState<Role>('member');
  const [created, setCreated] = useState<CreatedInvitation>();
  const link =
    created && (created.url ?? `${location.origin}/invite/${created.token}`);

  function change(next: boolean) {
    onOpenChange(next);
    if (!next) setCreated(undefined);
  }

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const note = String(new FormData(event.currentTarget).get('note'));
    create.mutate({note: note.trim(), role}, {onSuccess: setCreated});
  }

  return (
    <Dialog open={open} onOpenChange={change}>
      <DialogContent className="max-w-md">
        {created && link ? (
          <>
            <DialogHeader>
              <DialogTitle>Invitation ready</DialogTitle>
              <DialogDescription>
                Send this link yourself. It works once and expires{' '}
                {formatRelative(created.invitation.expires_at)}. Copy it now:
                Bloom does not show it again.
              </DialogDescription>
            </DialogHeader>
            <div className="flex gap-2">
              <Input
                readOnly
                value={link}
                aria-label="Invitation link"
                className="font-mono text-[0.8125rem]"
                onFocus={event => event.currentTarget.select()}
              />
              <Button onClick={() => copy(link, 'Link')}>
                <CopyIcon />
                Copy
              </Button>
            </div>
          </>
        ) : (
          <form onSubmit={submit} className="flex flex-col gap-6">
            <DialogHeader>
              <DialogTitle>Invite someone</DialogTitle>
              <DialogDescription>
                Bloom makes a single-use link. It does not send email.
              </DialogDescription>
            </DialogHeader>
            <Field
              label="Note"
              hint="Optional. Who it is for; they see it when they open the link."
            >
              {id => (
                <Input
                  id={id}
                  name="note"
                  placeholder="For Noor"
                  maxLength={200}
                  autoComplete="off"
                  autoFocus
                />
              )}
            </Field>
            <Field
              label="Role"
              hint="Admins can install modules, manage models and invite others."
            >
              {() => <RoleSelect value={role} onChange={setRole} />}
            </Field>
            <DialogFooter>
              <SubmitButton pending={create.isPending}>
                Create link
              </SubmitButton>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

function UsersTab() {
  const users = useUsers();
  const invitations = useInvitations();
  const revoke = useDeleteInvitation();
  const [inviting, setInviting] = useState(false);
  return (
    <div className="max-w-3xl space-y-(--space-section)">
      <section>
        <SectionTitle
          title="People"
          description="Everyone with an account on this Bloom."
          action={
            <Button onClick={() => setInviting(true)}>
              <PlusIcon />
              Invite someone
            </Button>
          }
        />
        <QueryView query={users} skeleton={listSkeleton}>
          {list => (
            <Card className="p-0">
              <ul className="divide-y">
                {list.map(user => (
                  <UserRow key={user.id} user={user} />
                ))}
              </ul>
            </Card>
          )}
        </QueryView>
      </section>
      <section>
        <SectionTitle
          title="Pending invitations"
          description="Links that have not been used yet."
        />
        <QueryView query={invitations} skeleton={listSkeleton}>
          {list =>
            list.length === 0 ? (
              <EmptyState
                title="No pending invitations"
                description="Registration is closed. An invitation is the only way in."
              />
            ) : (
              <Card className="p-0">
                <ul className="divide-y">
                  {list.map(invitation => (
                    <li
                      key={invitation.id}
                      className="flex flex-wrap items-center gap-x-4 gap-y-3 px-(--space-card) py-4"
                    >
                      <div className="min-w-0 flex-1 basis-48">
                        <p className="truncate font-medium">
                          {invitation.note || 'Anyone with the link'}
                        </p>
                        <p className="text-muted-foreground">
                          Made {formatRelative(invitation.created_at)} · Expires{' '}
                          {formatRelative(invitation.expires_at)}
                        </p>
                      </div>
                      <Badge variant="outline" className="capitalize">
                        {invitation.role}
                      </Badge>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => revoke.mutate(invitation.id)}
                      >
                        Revoke
                      </Button>
                    </li>
                  ))}
                </ul>
              </Card>
            )
          }
        </QueryView>
      </section>
      <InviteDialog open={inviting} onOpenChange={setInviting} />
    </div>
  );
}

// --- Devices ----------------------------------------------------------------

function PairDialog({
  open,
  onOpenChange,
  pairing,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  pairing: ReturnType<typeof useCreatePairing>;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Pair a device</DialogTitle>
          <DialogDescription>
            Open the Bloom app on your phone and scan the QR code, or type the
            code under it. It works once and expires in ten minutes.
          </DialogDescription>
        </DialogHeader>
        <div className="flex aspect-square items-center justify-center rounded-xl border bg-muted/40 p-6">
          {pairing.isPending ? (
            <Spinner className="size-5 text-muted-foreground" />
          ) : pairing.data ? (
            <QrCode
              value={pairing.data.qr}
              className="size-full motion-enter"
            />
          ) : (
            <p role="alert" className="text-center text-muted-foreground">
              {pairing.error?.message}
            </p>
          )}
        </div>
        {pairing.data && (
          <p className="text-center motion-enter">
            <span className="block text-[0.8125rem] text-muted-foreground">
              Or type
            </span>
            <span className="font-mono text-2xl font-semibold tracking-[0.15em] select-all">
              {pairing.data.code.slice(0, 4)}-{pairing.data.code.slice(4)}
            </span>
          </p>
        )}
      </DialogContent>
    </Dialog>
  );
}

function DevicesTab() {
  const devices = useDevices();
  const revoke = useRevokeDevice();
  const confirm = useConfirm();
  const pairing = useCreatePairing();
  const [pairOpen, setPairOpen] = useState(false);
  const pairButton = (
    <Button
      onClick={() => {
        // A pairing code is single-use, so each opening asks for a new one.
        pairing.mutate();
        setPairOpen(true);
      }}
    >
      <PlusIcon />
      Pair a device
    </Button>
  );

  async function onRevoke(id: string, name: string) {
    const confirmed = await confirm({
      title: `Unpair ${name}?`,
      message: 'It is signed out at once. Pair it again to bring it back.',
      confirmLabel: 'Unpair',
      destructive: true,
    });
    if (confirmed) revoke.mutate(id);
  }

  return (
    <section className="max-w-3xl">
      <SectionTitle
        title="Devices"
        description="Phones and tablets signed in to your account."
        action={pairButton}
      />
      <QueryView query={devices} skeleton={listSkeleton}>
        {list =>
          list.length === 0 ? (
            <EmptyState
              title="No devices paired"
              description="Pair your phone to use your modules away from the desk. It talks to this machine directly."
              action={pairButton}
            />
          ) : (
            <Card className="p-0">
              <ul className="divide-y">
                {list.map(device => (
                  <li
                    key={device.id}
                    className="flex flex-wrap items-center gap-x-4 gap-y-3 px-(--space-card) py-4"
                  >
                    <span className="flex size-10 items-center justify-center rounded-lg bg-secondary">
                      <SmartphoneIcon className="size-[1.125rem]" />
                    </span>
                    <div className="min-w-0 flex-1 basis-48">
                      <p className="truncate font-medium">{device.name}</p>
                      <p className="text-muted-foreground">
                        Paired {formatDate(device.created_at)} · Last used{' '}
                        {formatRelative(device.last_used_at)}
                      </p>
                    </div>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => onRevoke(device.id, device.name)}
                    >
                      Unpair
                    </Button>
                  </li>
                ))}
              </ul>
            </Card>
          )
        }
      </QueryView>
      <PairDialog
        open={pairOpen}
        onOpenChange={setPairOpen}
        pairing={pairing}
      />
    </section>
  );
}

// --- System -----------------------------------------------------------------

function SystemTab() {
  const system = useSystemInfo();
  return (
    <section className="max-w-3xl">
      <SectionTitle title="System" description="About this installation." />
      <QueryView query={system} skeleton={listSkeleton}>
        {info => (
          <Card className="p-0">
            <dl className="divide-y">
              {[
                ['Name', info.name],
                ['Version', info.version],
                ['Address', info.public_url ?? location.origin],
                [
                  'Model manager',
                  info.models_reachable ? 'Connected' : 'Not reachable',
                ],
              ].map(([label, value]) => (
                <div
                  key={label}
                  className="flex flex-wrap gap-x-6 gap-y-1 px-(--space-card) py-4"
                >
                  <dt className="w-40 text-muted-foreground">{label}</dt>
                  <dd className="min-w-0 flex-1 basis-48 break-words">
                    {value}
                  </dd>
                </div>
              ))}
            </dl>
          </Card>
        )}
      </QueryView>
    </section>
  );
}

export default function Settings() {
  useCrumbs({label: 'Settings'});
  const admin = useCurrentUser().role === 'admin';
  const [params, setParams] = useSearchParams();
  return (
    <div className="page">
      <PageHeader title="Settings" />
      <Tabs
        value={params.get('tab') ?? 'profile'}
        onValueChange={tab =>
          setParams(tab === 'profile' ? {} : {tab}, {replace: true})
        }
      >
        <TabsList>
          <TabsTrigger value="profile">Profile</TabsTrigger>
          {admin && <TabsTrigger value="users">People</TabsTrigger>}
          <TabsTrigger value="devices">Devices</TabsTrigger>
          <TabsTrigger value="system">System</TabsTrigger>
        </TabsList>
        <TabsContent value="profile">
          <ProfileTab />
        </TabsContent>
        {admin && (
          <TabsContent value="users">
            <UsersTab />
          </TabsContent>
        )}
        <TabsContent value="devices">
          <DevicesTab />
        </TabsContent>
        <TabsContent value="system">
          <SystemTab />
        </TabsContent>
      </Tabs>
    </div>
  );
}
