import {StickyNoteIcon} from 'lucide-react';
import {Link, useNavigate, useParams} from 'react-router';

import {
  Avatar,
  Button,
  Field,
  Form,
  FormError,
  Input,
  PasswordInput,
  Skeleton,
  SubmitButton,
} from '@bloom/ui';
import {useAcceptInvitation, useInvitationLookup} from '~/data/queries';
import {formatRelative} from '~/lib/format';

export default function Invite() {
  const {token = ''} = useParams();
  const lookup = useInvitationLookup(token);
  const accept = useAcceptInvitation();
  const navigate = useNavigate();

  if (lookup.isPending) {
    return (
      <div className="flex flex-col gap-6" aria-busy>
        <div className="space-y-3">
          <Skeleton className="h-8 w-2/3" />
          <Skeleton className="h-4 w-1/2" />
        </div>
        {[1, 2, 3].map(row => (
          <Skeleton key={row} className="h-10 rounded-lg" />
        ))}
        <Skeleton className="h-11 rounded-lg" />
      </div>
    );
  }

  if (lookup.isError) {
    return (
      <div className="flex flex-col gap-6">
        <title>Invitation · Bloom</title>
        <div className="space-y-2">
          <h1 className="text-2xl font-semibold tracking-tight">
            This invitation has ended
          </h1>
          <p className="text-muted-foreground">{lookup.error.message}</p>
        </div>
        <Button asChild variant="secondary" size="lg">
          <Link to="/login" viewTransition>
            Go to sign in
          </Link>
        </Button>
      </div>
    );
  }

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    accept.mutate(
      {
        token,
        name: String(form.get('name')),
        email: String(form.get('email')),
        password: String(form.get('password')),
      },
      {onSuccess: () => navigate('/', {viewTransition: true})},
    );
  }

  const {
    role,
    note,
    expires_at: expiresAt,
    invited_by: invitedBy,
    instance_name: instance,
  } = lookup.data;
  return (
    <Form onSubmit={submit} className="flex flex-col gap-6">
      <title>Join · Bloom</title>
      <div className="space-y-3">
        {invitedBy && <Avatar name={invitedBy} className="size-10 text-sm" />}
        <h1 className="text-2xl font-semibold tracking-tight">
          {invitedBy
            ? `${invitedBy.split(' ')[0]} invited you to Bloom`
            : 'You’re invited to Bloom'}
        </h1>
        <p className="text-muted-foreground">
          Join <span className="font-medium text-foreground">{instance}</span>{' '}
          as {/^[aeiou]/i.test(role) ? 'an' : 'a'} {role.toLowerCase()}. The
          invitation works once and expires {formatRelative(expiresAt)}.
        </p>
        {note && (
          <p className="flex items-center gap-2 text-caption break-words text-muted-foreground">
            <StickyNoteIcon className="size-3.5 shrink-0" />
            {note}
          </p>
        )}
      </div>
      <Field label="Name">
        {id => (
          <Input id={id} name="name" autoComplete="name" required autoFocus />
        )}
      </Field>
      <Field label="Email">
        {id => (
          <Input
            id={id}
            name="email"
            type="email"
            autoComplete="username"
            required
          />
        )}
      </Field>
      <Field label="Password" hint="At least 8 characters.">
        {id => (
          <PasswordInput
            id={id}
            name="password"
            autoComplete="new-password"
            minLength={8}
            required
          />
        )}
      </Field>
      <FormError error={accept.error} />
      <SubmitButton size="lg" pending={accept.isPending}>
        Create account
      </SubmitButton>
    </Form>
  );
}
