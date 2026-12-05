import {EyeIcon, EyeOffIcon, LoaderCircleIcon} from 'lucide-react';
import {useId, useState} from 'react';

import {Button} from './button';
import {Input} from './input';
import {Label} from './label';
import {cn} from '../cn';

/** `setup_token` → `Setup token`. */
function humanise(key: string): string {
  const words = key.replaceAll('_', ' ');
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function Spinner({className}: {className?: string}) {
  return <LoaderCircleIcon className={cn('size-4 animate-spin', className)} />;
}

/** A labelled control. `children` receives the id that ties them together. */
function Field({
  label,
  hint,
  children,
  className,
}: {
  label: string;
  hint?: React.ReactNode;
  children: (id: string) => React.ReactNode;
  className?: string;
}) {
  const id = useId();
  return (
    <div className={cn('flex flex-col gap-2', className)}>
      <Label htmlFor={id}>{label}</Label>
      {children(id)}
      {hint && <p className="text-[0.8125rem] text-muted-foreground">{hint}</p>}
    </div>
  );
}

function PasswordInput({className, ...props}: React.ComponentProps<'input'>) {
  const [visible, setVisible] = useState(false);
  return (
    <div className="relative">
      <Input
        type={visible ? 'text' : 'password'}
        className={cn('pr-11', className)}
        {...props}
      />
      <button
        type="button"
        aria-label={visible ? 'Hide password' : 'Show password'}
        aria-pressed={visible}
        onClick={() => setVisible(value => !value)}
        className="absolute top-1/2 right-1.5 flex size-8 -translate-y-1/2 items-center justify-center rounded-md text-muted-foreground transition-colors hover:text-foreground"
      >
        {visible ? (
          <EyeOffIcon className="size-4" />
        ) : (
          <EyeIcon className="size-4" />
        )}
      </button>
    </div>
  );
}

/** An error carrying an RFC 9457 problem document with field errors. */
interface ProblemError extends Error {
  problem?: {errors?: Array<{loc: Array<string | number>; message: string}>};
}

/** What went wrong with a form, said once, above its button. */
function FormError({error}: {error: Error | null}) {
  if (!error) return null;
  const fields =
    'problem' in error ? ((error as ProblemError).problem?.errors ?? []) : [];
  return (
    <div
      role="alert"
      className="space-y-1 rounded-lg bg-destructive/10 px-3.5 py-2.5 break-words text-destructive motion-enter"
    >
      <p>{error.message}</p>
      {fields.map(field => (
        <p key={field.loc.join('.')} className="text-[0.8125rem]">
          {humanise(String(field.loc.at(-1)))}: {field.message}
        </p>
      ))}
    </div>
  );
}

function SubmitButton({
  pending,
  children,
  ...props
}: React.ComponentProps<typeof Button> & {pending: boolean}) {
  return (
    <Button type="submit" disabled={pending} {...props}>
      {pending && <Spinner />}
      {children}
    </Button>
  );
}

export {Field, FormError, humanise, PasswordInput, Spinner, SubmitButton};
