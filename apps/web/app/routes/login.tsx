import {Navigate, useNavigate} from 'react-router';

import {Field, FormError, PasswordInput, SubmitButton} from '~/components/form';
import {Input} from '~/components/ui/input';
import {useLogin, useSetupStatus} from '~/data/queries';

export default function Login() {
  const setup = useSetupStatus();
  const login = useLogin();
  const navigate = useNavigate();

  if (setup.data?.needs_setup) return <Navigate to="/setup" replace />;

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    login.mutate(
      {
        email: String(form.get('email')),
        password: String(form.get('password')),
      },
      {onSuccess: () => navigate('/', {viewTransition: true})},
    );
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-6">
      <title>Sign in · Bloom</title>
      <div className="space-y-2">
        <h1 className="text-2xl font-semibold tracking-tight">Welcome back</h1>
        <p className="text-muted-foreground">Sign in to your Bloom.</p>
      </div>
      <Field label="Email">
        {id => (
          <Input
            id={id}
            name="email"
            type="email"
            autoComplete="username"
            placeholder="you@example.com"
            required
            autoFocus
          />
        )}
      </Field>
      <Field label="Password">
        {id => (
          <PasswordInput
            id={id}
            name="password"
            autoComplete="current-password"
            required
          />
        )}
      </Field>
      <FormError error={login.error} />
      <SubmitButton size="lg" pending={login.isPending}>
        Sign in
      </SubmitButton>
      <p className="text-center text-[0.8125rem] text-muted-foreground">
        No account? Ask whoever runs this Bloom for an invitation.
      </p>
    </form>
  );
}
