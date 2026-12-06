import {EyeIcon, EyeOffIcon, LoaderCircleIcon} from 'lucide-react';
import {
  createContext,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';

import {Button} from './button';
import {fieldProblem} from './field-problem';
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

// What `Form` found wrong with its fields, by the control's id, and the ids
// a `Field` shows the problem of.
const FieldProblems = createContext<{
  problems: Record<string, string>;
  shown: Set<string>;
}>({problems: {}, shown: new Set()});

type Control = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;

/** What a control outside a `Field` is called in a message about it. */
function nameOf(control: Control): string {
  return (
    control.labels?.[0]?.textContent?.trim() ||
    control.getAttribute('aria-label') ||
    humanise(control.name || control.type)
  );
}

/**
 * A form that checks its own fields: the browser's bubbles never show.
 * On submit, a control that fails its `required`, `type`, `minLength`,
 * `pattern` or range gets a sentence under it, in its `Field` (a control
 * outside one, in a list at the top), and the first takes the focus, which
 * reads the sentence out; `onSubmit` runs only when none fails. A sentence
 * goes as soon as the person types in its field.
 */
function Form({
  onSubmit,
  onInput,
  children,
  ...props
}: React.ComponentProps<'form'>) {
  const [problems, setProblems] = useState<Record<string, string>>({});
  const [loose, setLoose] = useState<string[]>([]);
  const [shown] = useState(() => new Set<string>());
  const first = useRef<Control>(undefined);
  // After the commit, so the control is already marked invalid and
  // described by its sentence when the focus reads it out.
  useEffect(() => {
    first.current?.focus();
    first.current = undefined;
  }, [problems]);
  return (
    <FieldProblems.Provider value={{problems, shown}}>
      <form
        noValidate
        {...props}
        onInput={event => {
          const {id} = event.target as Element;
          if (problems[id]) {
            setProblems(found => {
              const rest = {...found};
              delete rest[id];
              return rest;
            });
          }
          onInput?.(event);
        }}
        onSubmit={event => {
          const found: Record<string, string> = {};
          const outside: string[] = [];
          first.current = undefined;
          for (const element of event.currentTarget.elements) {
            const control = element as Control;
            if (!('validity' in control) || control.validity.valid) continue;
            const problem = fieldProblem(control) ?? '';
            if (control.id && shown.has(control.id)) {
              found[control.id] = problem;
            } else {
              outside.push(`${nameOf(control)}: ${problem}`);
            }
            first.current ??= control;
          }
          setProblems(found);
          setLoose(outside);
          if (first.current) {
            event.preventDefault();
            return;
          }
          onSubmit?.(event);
        }}
      >
        {loose.length > 0 && (
          <div
            role="alert"
            className="rounded-lg bg-destructive/10 px-3.5 py-2.5 text-caption text-destructive motion-enter"
          >
            {loose.map(problem => (
              <p key={problem}>{problem}</p>
            ))}
          </div>
        )}
        {children}
      </form>
    </FieldProblems.Provider>
  );
}

/**
 * A labelled control. `children` receives the id that ties them together;
 * inside a `Form`, what is wrong with the control shows in place of the
 * hint, and describes the control as the hint did.
 */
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
  const {problems, shown} = useContext(FieldProblems);
  const problem = problems[id];
  const said = problem ? `${id}-problem` : hint ? `${id}-hint` : undefined;
  useEffect(() => {
    shown.add(id);
    return () => void shown.delete(id);
  }, [id, shown]);
  // The control is the caller's: it learns what describes it from here.
  useEffect(() => {
    const control = document.getElementById(id);
    if (!control) return;
    if (said) control.setAttribute('aria-describedby', said);
    if (problem) control.setAttribute('aria-invalid', 'true');
    return () => {
      control.removeAttribute('aria-describedby');
      control.removeAttribute('aria-invalid');
    };
  }, [id, said, problem]);
  return (
    <div className={cn('flex flex-col gap-2', className)}>
      <Label htmlFor={id}>{label}</Label>
      {children(id)}
      {problem ? (
        <p
          id={`${id}-problem`}
          className="text-caption text-destructive motion-enter"
        >
          {problem}
        </p>
      ) : (
        hint && (
          <p id={`${id}-hint`} className="text-caption text-muted-foreground">
            {hint}
          </p>
        )
      )}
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
        <p key={field.loc.join('.')} className="text-caption">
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

export {Field, Form, FormError, humanise, PasswordInput, Spinner, SubmitButton};
